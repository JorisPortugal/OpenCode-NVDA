# -*- coding: utf-8 -*-
# Copyright (c) 2026 Jorge Amaral
# SPDX-License-Identifier: GPL-2.0-or-later
# This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 2 of the License, or (at your option) any later version.
# See the LICENSE file for the full license text.
"""OpenCode Desktop: progressive, virtualized timeline navigation for NVDA."""
import os
import time
import traceback

import api
import appModuleHandler
import controlTypes
import core
import ui
import UIAHandler


class AppModule(appModuleHandler.AppModule):
    # Shift+Tab is deliberately not intercepted.
    __gestures = {
        "kb:NVDA+control+f12": "diagnoseTimeline",
        "kb:alt+1": "timelineStart",
        "kb:alt+2": "timelineEnd",
        "kb:alt+3": "focusPrompt",
        "kb:downArrow": "timelineNext",
        "kb:upArrow": "timelinePrevious",
        "kb:space": "timelineSpace",
    }

    MAX_SEARCH_NODES = 3000
    MAX_TIMELINE_NODES = 900
    MAX_CHILDREN_PER_NODE = 100
    SCROLL_SETTLE_MS = 200
    PREFETCH_MARGIN = 5

    def __init__(self, *args, **kwargs):
        super(AppModule, self).__init__(*args, **kwargs)
        self._timeline = None
        self._scrollContainer = None
        self._items = []
        self._historyGroups = []
        self._index = None
        self._selectedKey = None
        self._navigationActive = False
        self._metadata = {}
        self._pendingStart = None
        self._scrollPending = False
        self._prefetchBlocked = {-1: False, 1: False}
        self._generation = 0
        self._refreshPending = False
        self._boundaryRefreshNotBefore = 0.0

    def _role(self, name):
        return getattr(controlTypes.Role, name, None)

    def _getMetadata(self, obj):
        key = id(obj)
        cached = self._metadata.get(key)
        if cached is not None:
            return cached
        try:
            name = (getattr(obj, "name", None) or "").strip()
        except Exception:
            name = ""
        try:
            value = (getattr(obj, "value", None) or "").strip()
        except Exception:
            value = ""
        try:
            role = obj.role
        except Exception:
            role = None
        try:
            aid = getattr(obj, "UIAAutomationId", "") or ""
        except Exception:
            aid = ""
        try:
            states = getattr(obj, "states", set()) or set()
            focusable = bool(getattr(obj, "isFocusable", False)) or (
                controlTypes.State.FOCUSABLE in states
            )
        except Exception:
            focusable = False
        data = (name, value, role, aid, focusable)
        self._metadata[key] = data
        return data

    def _parent(self, obj):
        try:
            return obj.parent
        except Exception:
            return None

    def _children(self, obj):
        # NVDA exposes the UIA control-view children as a list. Prefer that
        # complete list; retain firstChild/next as a compatibility fallback.
        try:
            children = getattr(obj, "children", None)
            if children is not None:
                return list(children)[:self.MAX_CHILDREN_PER_NODE]
        except Exception:
            pass
        result = []
        try:
            child = obj.firstChild
            count = 0
            while child is not None and count < self.MAX_CHILDREN_PER_NODE:
                result.append(child)
                child = child.next
                count += 1
        except Exception:
            pass
        return result

    def _ancestorWithId(self, obj, automation_id):
        seen = set()
        while obj is not None and id(obj) not in seen:
            seen.add(id(obj))
            try:
                if getattr(obj, "UIAAutomationId", None) == automation_id:
                    return obj
            except Exception:
                pass
            obj = self._parent(obj)
        return None

    def _isPromptContext(self, obj):
        """Never take arrow keys away from an edit field or its popup."""
        seen = set()
        while obj is not None and id(obj) not in seen:
            seen.add(id(obj))
            try:
                aid = getattr(obj, "UIAAutomationId", "") or ""
                if aid == "prompt" or aid.startswith("prompt-"):
                    return True
                if obj.role == self._role("EDITABLETEXT"):
                    return True
            except Exception:
                pass
            obj = self._parent(obj)
        return False

    def _boundedFind(self, automation_id, root=None):
        # Prefer a supplied, relevant subtree (for example the active session)
        # over rootNVDAObject. The latter can expose a truncated UIA tree when
        # focus is in the composer, hiding the timeline behind many session tabs.
        if root is None:
            try:
                root = self.rootNVDAObject
            except Exception:
                root = None
        if root is None:
            return None
        # Breadth-first traversal is deliberate: timeline is a sibling of
        # composer inside the active session. A depth-first walk can spend its
        # entire budget inside a large message subtree before reaching it.
        queue = [root]
        seen = set()
        cursor = 0
        while cursor < len(queue) and len(seen) < self.MAX_SEARCH_NODES:
            obj = queue[cursor]
            cursor += 1
            marker = id(obj)
            if marker in seen:
                continue
            seen.add(marker)
            try:
                if getattr(obj, "UIAAutomationId", None) == automation_id:
                    return obj
            except Exception:
                pass
            queue.extend(self._children(obj))
        return None

    def _latestCopyButton(self):
        """Find the Copy response button in the latest reply footer.

        The footer is exposed inside the timeline subtree, but not necessarily
        as a direct child of timeline. Search only this bounded subtree and
        require both reply-footer and tail-msg_* ancestry.
        """
        timeline = self._locateTimeline()
        if timeline is None:
            return None
        stack = list(reversed(self._children(timeline)))
        seen = set()
        match = None
        while stack and len(seen) < self.MAX_TIMELINE_NODES:
            obj = stack.pop()
            if id(obj) in seen:
                continue
            seen.add(id(obj))
            try:
                aid = getattr(obj, "UIAAutomationId", "") or ""
                if aid == "copy" and obj.role == self._role("BUTTON"):
                    footer = self._ancestorWithId(obj, "reply-footer")
                    tail = obj
                    has_tail = False
                    while tail is not None:
                        try:
                            parent_id = getattr(tail, "UIAAutomationId", "") or ""
                            if parent_id.startswith("tail-msg_"):
                                has_tail = True
                                break
                        except Exception:
                            pass
                        tail = self._parent(tail)
                    if footer is not None and has_tail:
                        match = obj
            except Exception:
                pass
            stack.extend(reversed(self._children(obj)))
        return match

    def _locateTimeline(self):
        focus = api.getFocusObject()
        navigator = api.getNavigatorObject()

        # When Alt+1 is pressed from the prompt, timeline is not an ancestor
        # of focus. Both prompt and timeline share the active "session" root,
        # so search there first. This avoids the truncated application-root
        # traversal that previously reported "Cronologia encontrada: False".
        for candidate in (focus, navigator):
            found = self._ancestorWithId(candidate, "timeline")
            if found is not None:
                self._timeline = found
                return found

        session = self._ancestorWithId(focus, "session")
        if session is None:
            session = self._ancestorWithId(navigator, "session")
        if session is not None:
            current = self._boundedFind("timeline", session)
            if current is not None:
                self._timeline = current
                return current

        current = self._boundedFind("timeline")
        if current is not None:
            self._timeline = current
            return current

        # Do not reuse a stale timeline from another session/tab.
        self._timeline = None
        return None

    def _locateScrollContainer(self):
        timeline = self._locateTimeline()
        if timeline is None:
            self._scrollContainer = None
            return None
        current = self._parent(timeline)
        seen = set()
        while current is not None and id(current) not in seen:
            seen.add(id(current))
            try:
                aid = getattr(current, "UIAAutomationId", "") or ""
                if aid.startswith("scroll-") and not aid.endswith("-scroll-area"):
                    self._scrollContainer = current
                    return current
            except Exception:
                pass
            current = self._parent(current)
        return self._scrollContainer

    def _getScrollPattern(self):
        container = self._locateScrollContainer()
        if container is None:
            return None
        try:
            element = container.UIAElement
            pattern = element.GetCurrentPattern(UIAHandler.UIA_ScrollPatternId)
            return pattern.QueryInterface(UIAHandler.IUIAutomationScrollPattern)
        except Exception:
            return None

    def _scrollPercent(self):
        try:
            pattern = self._getScrollPattern()
            if pattern is not None:
                return float(pattern.CurrentVerticalScrollPercent)
        except Exception:
            pass
        return None

    def _isUseful(self, obj):
        try:
            name, value, role, aid, focusable = self._getMetadata(obj)
            if not name and not value:
                return False
            if aid in ("verb", "count", "rail") or aid.startswith("file-actions-"):
                return False
            if name.casefold() in (
                "leu", "executou", "editou", "explorou", "raciocínio",
                "read", "executed", "edited",
            ):
                return False
            if role in (self._role("BUTTON"), self._role("LINK")):
                return True
            text_roles = (
                "STATICTEXT", "TEXT", "HEADING", "PARAGRAPH",
                "LISTITEM", "CHECKBOX", "RADIOBUTTON", "MENUITEM",
                "TAB", "TREEVIEWITEM", "TABLECELL", "CELL",
            )
            accepted = {self._role(item) for item in text_roles}
            accepted.discard(None)
            return role in accepted
        except Exception:
            return False

    def _groupKey(self, group):
        try:
            aid = getattr(group, "UIAAutomationId", "") or ""
            if aid:
                return aid
            return "group:%s:%s" % (getattr(group, "name", ""), id(group))
        except Exception:
            return "group:%s" % id(group)

    def _stableKey(self, obj, group, group_key):
        path = []
        current = obj
        seen = set()
        while current is not None and current is not group and id(current) not in seen:
            seen.add(id(current))
            name, value, role, aid, focusable = self._getMetadata(current)
            path.append((aid, str(role), name or value))
            current = self._parent(current)
        path.reverse()
        return (group_key, tuple(path))

    def _collectGroupEntries(self, group, group_key, max_nodes=None):
        result = []
        stack = [group]
        seen = set()
        node_limit = max_nodes or self.MAX_TIMELINE_NODES
        while stack and len(seen) < node_limit:
            obj = stack.pop()
            marker = id(obj)
            if marker in seen:
                continue
            seen.add(marker)
            if self._isUseful(obj):
                name, value, role, aid, focusable = self._getMetadata(obj)
                result.append({
                    "key": self._stableKey(obj, group, group_key),
                    "obj": obj,
                    "text": name or value,
                    "role": role,
                    "aid": aid,
                    "focusable": focusable,
                })
            stack.extend(reversed(self._children(obj)))
        return result

    def _collectSnapshotGroups(self, only_new=False):
        self._metadata = {}
        known_keys = {group["key"] for group in self._historyGroups} if only_new else set()
        timeline = self._locateTimeline()
        if timeline is None:
            return []
        groups = []
        for child in self._children(timeline):
            try:
                aid = getattr(child, "UIAAutomationId", "") or ""
            except Exception:
                aid = ""
            if not (aid.startswith("t-msg_") or aid.startswith("th-msg_") or aid.startswith("c-call-") or aid.startswith("tail-msg_")):
                continue
            key = self._groupKey(child)
            if key in known_keys:
                continue
            groups.append({"key": key, "entries": self._collectGroupEntries(child, key)})
        return groups

    def _mergeSnapshotGroups(self, snapshot, direction=None):
        """Merge the currently rendered virtual window into the known sequence."""
        if not self._historyGroups:
            self._historyGroups = list(snapshot)
        else:
            old_keys = [group["key"] for group in self._historyGroups]
            new_keys = [group["key"] for group in snapshot]
            old_set = set(old_keys)
            new_map = {group["key"]: group for group in snapshot}

            # Refresh groups currently in the UIA tree. This also handles
            # activity expansion/collapse without rebuilding off-screen history.
            for index, group in enumerate(self._historyGroups):
                if group["key"] in new_map:
                    self._historyGroups[index] = new_map[group["key"]]

            additions = [group for group in snapshot if group["key"] not in old_set]
            if direction is not None and direction < 0:
                first_common = next((i for i, key in enumerate(new_keys) if key in old_set), None)
                if first_common is not None:
                    prefix = [g for g in snapshot[:first_common] if g["key"] not in old_set]
                else:
                    prefix = additions
                if prefix:
                    self._historyGroups = prefix + self._historyGroups
            elif direction is not None and direction > 0:
                last_common = next((i for i in range(len(new_keys) - 1, -1, -1) if new_keys[i] in old_set), None)
                if last_common is not None:
                    suffix = [g for g in snapshot[last_common + 1:] if g["key"] not in old_set]
                else:
                    suffix = additions
                if suffix:
                    self._historyGroups.extend(suffix)
            else:
                if additions:
                    self._historyGroups.extend(additions)

        self._items = [
            entry
            for group in self._historyGroups
            for entry in group["entries"]
        ]
        return self._items

    def _resetHistory(self):
        self._generation += 1
        self._historyGroups = []
        self._items = []
        self._index = None
        self._selectedKey = None
        self._metadata = {}
        self._pendingStart = None
        self._scrollPending = False
        self._prefetchBlocked = {-1: False, 1: False}
        self._refreshPending = False
        self._boundaryRefreshNotBefore = 0.0

    def _setScrollPercent(self, percent):
        container = self._locateScrollContainer()
        pattern = self._getScrollPattern()
        if container is None or pattern is None:
            return False
        try:
            # ScrollPattern works without keyboard focus. Focusing this
            # container makes NVDA announce "conteúdo rolável, grupo sob o foco"
            # and leaves the user on the scroll area instead of the reply.
            pattern.SetScrollPercent(-1.0, float(percent))
            return True
        except Exception:
            return False

    def _start(self, last=False):
        if self._locateTimeline() is None:
            ui.message("Não foi possível localizar a cronologia. Coloca o foco numa mensagem e tenta novamente.")
            return
        self._resetHistory()
        self._navigationActive = True

        # Alt+1 enters the currently visible timeline without jumping to its
        # beginning or end. Alt+2 is the explicit jump-to-latest command.
        if not last:
            self._mergeSnapshotGroups(self._collectSnapshotGroups())
            if not self._items:
                ui.message("Não foram encontrados conteúdos acessíveis na cronologia.")
                return
            self._index = 0
            self._selectedKey = self._items[0]["key"]

            # Alt+1 must actually leave the prompt. Timeline text nodes are
            # commonly not focusable, so anchor real keyboard focus on the
            # first focusable control anywhere in the visible timeline while
            # keeping the logical reading position at its first text entry.
            anchor = next((
                item for item in self._items
                if item["focusable"]
                and item["role"] in (self._role("BUTTON"), self._role("LINK"))
            ), None)
            if anchor is not None:
                self._setRealFocus(anchor["obj"])
            self._announceEntry(self._items[0])
            return

        self._pendingStart = True
        if not self._setScrollPercent(100.0):
            self._mergeSnapshotGroups(self._collectSnapshotGroups())
            self._finishStart(True)
            return
        core.callLater(self.SCROLL_SETTLE_MS, self._finishStart, True)

    def _finishStart(self, last):
        if self._pendingStart is None:
            return
        self._pendingStart = None
        self._mergeSnapshotGroups(self._collectSnapshotGroups())
        if not self._items:
            ui.message("Não foram encontrados conteúdos acessíveis na cronologia.")
            return
        if last:
            # The latest tail-msg_* is now a normal timeline group. Its Copy
            # response button is therefore already in the chronological list.
            # Select that existing entry; never append a synthetic duplicate.
            copy_indexes = [
                i for i, entry in enumerate(self._items)
                if entry["aid"] == "copy" and entry["focusable"]
            ]
            if copy_indexes:
                self._index = copy_indexes[-1]
            else:
                candidates = [i for i, entry in enumerate(self._items) if entry["role"] in (
                    self._role("BUTTON"), self._role("LINK")
                ) and entry["focusable"]]
                self._index = candidates[-1] if candidates else len(self._items) - 1
        else:
            self._index = 0
        self._selectedKey = self._items[self._index]["key"]
        selected = self._items[self._index]
        if selected.get("aid") == "copy":
            # Alt+2 deliberately lands on the real Copy response button.
            # setFocus() causes NVDA to announce its name and role. Do not
            # follow it with ui.message(), which repeated the name and made
            # NVDA say "Copiar resposta, botão, Copiar resposta".
            self._setRealFocus(selected["obj"])
            return
        self._announceEntry(selected)

    def script_timelineStart(self, gesture):
        self._start(False)

    def script_timelineEnd(self, gesture):
        self._start(True)

    def script_focusPrompt(self, gesture):
        prompt = self._ancestorWithId(api.getFocusObject(), "prompt")
        if prompt is None:
            prompt = self._boundedFind("prompt")
        if prompt is None:
            gesture.send()
            return
        self._navigationActive = False
        self._resetHistory()
        if not self._setRealFocus(prompt):
            gesture.send()

    def _setRealFocus(self, obj):
        """Move Windows focus and make NVDA process that focus change now."""
        focused = False
        try:
            # This changes the real Windows/UIA keyboard focus.
            obj.setFocus()
            focused = True
        except Exception:
            try:
                obj.UIAElement.SetFocus()
                focused = True
            except Exception:
                return False

        # Do not speak a separate ui.message before NVDA processes the focus
        # event: that caused "Copiar resposta" followed by the same button
        # announcement a moment later. Flush the pending focus event here so
        # the name and role are spoken once, immediately, before this script
        # returns and before the next arrow key can be handled.
        try:
            api.processPendingEvents()
        except Exception:
            pass

        # UIA may have moved Windows focus before NVDA's queued event ran.
        # Synchronize NVDA's internal focus only if the event did not do so.
        try:
            current = api.getFocusObject()
            if current != obj:
                api.setFocusObject(obj)
        except Exception:
            pass
        return focused

    def _announceEntry(self, entry):
        """Announce the logical item without moving Windows/UIA focus.

        The timeline uses its own sequential cursor. Moving real focus to every
        button or link causes expensive UIA focus events and makes arrow
        navigation sluggish. Real focus is changed only for explicit commands
        such as entering the timeline or jumping to Copy response.
        """
        if entry:
            text = entry.get("text", "")
            if text:
                ui.message(text)

    def _reindexSelected(self, selected_key):
        if selected_key is None:
            return False
        for index, entry in enumerate(self._items):
            if entry["key"] == selected_key:
                self._index = index
                self._selectedKey = selected_key
                return True
        return False

    def _refreshAtEnd(self, generation):
        """Refresh newly rendered activity steps after the user reaches the end.

        This is deliberately deferred out of the arrow-key handler. It is an
        on-demand boundary refresh, not a timer or a scan on every key press.
        """
        if generation != self._generation:
            return
        self._refreshPending = False
        if not self._navigationActive:
            return
        self._advanceAtEnd()

    def _advanceAtEnd(self):
        """At the logical end, only advance for genuinely newer content.

        Never use a page scroll as a substitute for the next timeline item:
        at the end of the current sequence that can expose older controls and
        make Down appear to move backwards.
        """
        selected = self._selectedKey
        if selected is None:
            return False

        # Refresh the rendered tail. This also updates the last message group
        # when OpenCode adds text to an existing response.
        snapshot = self._collectSnapshotGroups()
        self._mergeSnapshotGroups(snapshot, direction=1)
        if not self._reindexSelected(selected):
            # The selected item may have been virtualized out of the tree.
            # Keep the logical end stable rather than guessing another index.
            return False

        target = self._index + 1
        if target < len(self._items):
            self._index = target
            self._selectedKey = self._items[target]["key"]
            self._announceEntry(self._items[target])
            return True

        # There may still be unrendered older content below the current
        # viewport. It is safe to fetch it only when the scroll position
        # proves that we are not already at the bottom.
        percent = self._scrollPercent()
        if percent is not None and percent < 99.5:
            return None
        return False

    def _afterPrefetch(self, direction, old_selected, old_percent, generation):
        if generation != self._generation:
            return
        self._scrollPending = False
        if not self._navigationActive:
            return
        before = len(self._historyGroups)
        snapshot = self._collectSnapshotGroups(only_new=True)
        self._mergeSnapshotGroups(snapshot, direction)
        added = len(self._historyGroups) - before
        if added <= 0:
            # Do not keep shifting the viewport while the user is still
            # reading the last few entries. Retry only when the boundary is
            # actually reached.
            self._prefetchBlocked[direction] = True
            return
        self._prefetchBlocked[direction] = False
        self._reindexSelected(old_selected)

    def _prefetch(self, direction):
        if self._scrollPending or self._prefetchBlocked.get(direction, False):
            return
        pattern = self._getScrollPattern()
        if pattern is None:
            return
        old_selected = self._selectedKey
        old_percent = self._scrollPercent()
        generation = self._generation
        try:
            if direction < 0:
                pattern.Scroll(UIAHandler.ScrollAmount_NoAmount, UIAHandler.ScrollAmount_LargeDecrement)
            else:
                pattern.Scroll(UIAHandler.ScrollAmount_NoAmount, UIAHandler.ScrollAmount_LargeIncrement)
        except Exception:
            return
        self._scrollPending = True
        core.callLater(self.SCROLL_SETTLE_MS, self._afterPrefetch, direction, old_selected, old_percent, generation)

    def _afterScroll(self, direction, old_percent, old_selected, generation):
        if generation != self._generation:
            return
        self._scrollPending = False
        if not self._navigationActive:
            return
        before = len(self._historyGroups)
        snapshot = self._collectSnapshotGroups(only_new=True)
        self._mergeSnapshotGroups(snapshot, direction)
        added = len(self._historyGroups) - before
        if added <= 0:
            self._prefetchBlocked[direction] = True
            return

        self._prefetchBlocked[direction] = False
        self._reindexSelected(old_selected)
        if self._index is None:
            self._index = 0 if direction > 0 else len(self._items) - 1
        target = self._index + direction
        if target < 0 or target >= len(self._items):
            return
        self._index = target
        self._selectedKey = self._items[target]["key"]
        self._announceEntry(self._items[target])

    def _scrollPage(self, direction, gesture):
        if self._scrollPending:
            return
        pattern = self._getScrollPattern()
        container = self._locateScrollContainer()
        old_percent = self._scrollPercent()
        old_selected = self._selectedKey
        generation = self._generation
        self._scrollPending = True
        if pattern is None or container is None:
            self._scrollPending = False
            gesture.send()
            self._scrollPending = True
            core.callLater(self.SCROLL_SETTLE_MS, self._afterScroll, direction, old_percent, old_selected, generation)
            return
        try:
            if direction < 0:
                pattern.Scroll(UIAHandler.ScrollAmount_NoAmount, UIAHandler.ScrollAmount_LargeDecrement)
            else:
                pattern.Scroll(UIAHandler.ScrollAmount_NoAmount, UIAHandler.ScrollAmount_LargeIncrement)
        except Exception:
            self._scrollPending = False
            gesture.send()
            self._scrollPending = True
        core.callLater(self.SCROLL_SETTLE_MS, self._afterScroll, direction, old_percent, old_selected, generation)

    def _move(self, gesture, direction):
        if self._isPromptContext(api.getFocusObject()):
            gesture.send()
            return
        if not self._navigationActive:
            gesture.send()
            return
        if self._pendingStart is not None:
            return
        if not self._items:
            self._mergeSnapshotGroups(self._collectSnapshotGroups())
        if not self._items:
            gesture.send()
            return
        if self._index is None:
            self._index = 0 if direction > 0 else len(self._items) - 1

        # New OpenCode activity rows may appear after Alt+1 has built the
        # initial snapshot. When the user reaches the logical end, schedule
        # one bounded refresh outside this key handler. This lets the user
        # follow "Working"/"Thinking" into its individual steps without
        # reintroducing periodic polling or blocking every arrow press.
        if direction > 0 and self._index >= len(self._items) - 1:
            now = time.monotonic()
            if not self._refreshPending and now >= self._boundaryRefreshNotBefore:
                self._refreshPending = True
                self._boundaryRefreshNotBefore = now + 0.35
                core.callLater(0, self._refreshAtEnd, self._generation)
            return

        target = self._index + direction
        if target < 0:
            self._scrollPage(direction, gesture)
            return
        if target >= len(self._items):
            return
        self._index = target
        self._selectedKey = self._items[target]["key"]
        self._announceEntry(self._items[target])

        # Load the next virtualized page while there are still a few entries
        # left to read, so the user does not hit a long pause at the boundary.
        if self._index is not None:
            if direction > 0 and len(self._items) - 1 - self._index <= self.PREFETCH_MARGIN:
                self._prefetch(1)
            elif direction < 0 and self._index <= self.PREFETCH_MARGIN:
                self._prefetch(-1)

    def script_timelineNext(self, gesture):
        self._move(gesture, 1)

    def script_timelinePrevious(self, gesture):
        self._move(gesture, -1)

    def script_timelineSpace(self, gesture):
        if self._isPromptContext(api.getFocusObject()) or not self._navigationActive:
            gesture.send()
            return
        if self._index is None or not (0 <= self._index < len(self._items)):
            return
        entry = self._items[self._index]
        if entry["role"] == self._role("BUTTON") and entry["aid"] == "trigger":
            try:
                entry["obj"].setFocus()
                gesture.send()
                self._selectedKey = entry["key"]
                core.callLater(self.SCROLL_SETTLE_MS, self._refreshAfterExpansion)
            except Exception:
                ui.message(entry.get("text", ""))
            return
        if entry["role"] in (self._role("BUTTON"), self._role("LINK")):
            try:
                entry["obj"].setFocus()
                gesture.send()
            except Exception:
                pass

    def _refreshAfterExpansion(self):
        if not self._navigationActive:
            return
        selected = self._selectedKey
        self._mergeSnapshotGroups(self._collectSnapshotGroups())
        if selected is not None:
            for i, entry in enumerate(self._items):
                if entry["key"] == selected:
                    self._index = i
                    break

    def script_diagnoseTimeline(self, gesture):
        folder = os.path.join(os.path.expanduser("~"), "Downloads", "opencode nvda")
        path = os.path.join(folder, "diagnostico_cronologia.txt")
        try:
            os.makedirs(folder, exist_ok=True)
            focus = api.getFocusObject()
            timeline = self._locateTimeline()
            snapshot = self._collectSnapshotGroups() if timeline is not None else []
            flat = [entry for group in snapshot for entry in group["entries"]]
            try:
                focus_info = []
                current = focus
                seen = set()
                while current is not None and id(current) not in seen and len(focus_info) < 12:
                    seen.add(id(current))
                    focus_info.append("%r/%r/%r" % (
                        getattr(current, "name", ""),
                        getattr(current, "role", None),
                        getattr(current, "UIAAutomationId", None),
                    ))
                    current = self._parent(current)
            except Exception:
                focus_info = ["indisponível"]
            with open(path, "w", encoding="utf-8") as stream:
                stream.write("OpenCode NVDA 1.18 - diagnóstico progressivo\n")
                stream.write("Ancestrais do foco: %s\n" % " <- ".join(focus_info))
                stream.write("Cronologia encontrada: %r\n" % (timeline is not None))
                stream.write("Contentor de deslocamento: %r\n" % (
                    getattr(self._scrollContainer, "UIAAutomationId", None)
                ))
                stream.write("Posição vertical: %r\n" % self._scrollPercent())
                stream.write("Grupos visíveis: %d\n" % len(snapshot))
                for group in snapshot:
                    stream.write("GRUPO %r | elementos=%d\n" % (
                        group["key"], len(group["entries"])
                    ))
                stream.write("Elementos visíveis: %d\n" % len(flat))
                for i, entry in enumerate(flat[:500]):
                    stream.write("%03d | %r | papel=%r | id=%r | focável=%r | grupo=%r\n" % (
                        i + 1, entry["text"], entry["role"], entry["aid"],
                        entry["focusable"], entry["key"][0]
                    ))
                stream.write("Elementos acumulados: %d\n" % len(self._items))
                copy_button = self._latestCopyButton()
                stream.write("Botão Copiar resposta encontrado: %r\n" % (copy_button is not None))
                if copy_button is not None:
                    stream.write("Botão Copiar resposta: nome=%r | id=%r | focável=%r\n" % (
                        getattr(copy_button, "name", ""),
                        getattr(copy_button, "UIAAutomationId", ""),
                        getattr(copy_button, "isFocusable", False),
                    ))
                stream.write("Índice: %r | navegação ativa: %r\n" % (
                    self._index, self._navigationActive
                ))
        except Exception:
            try:
                with open(path, "a", encoding="utf-8") as stream:
                    stream.write("\nERRO\n" + traceback.format_exc())
            except Exception:
                pass
            ui.message("Erro ao guardar o diagnóstico.")
            return
        ui.message("Diagnóstico guardado na pasta Transferências, opencode nvda.")
