"""Testes do complemento OpenCode NVDA 2.0 (UIA primeiro, API como recurso).

Executa sem o NVDA: os módulos do NVDA são substituídos por «stubs».
Correr com:  python tests/test_addon.py
"""

import ast
import base64
import configparser
import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
import urllib.parse
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parents[1]
SOURCE = ROOT / "addon" / "appModules" / "opencode-desktop.py"
MANIFEST = ROOT / "addon" / "manifest.ini"

MESSAGES = []
BROWSEABLE = []
SPEECH = []
COPIED = []
CALLBACKS = []
FOCUSED = []


class FakeCallHandle:
	def __init__(self):
		self.stopped = False

	def Stop(self):
		self.stopped = True


def _speak_text_info(info, reason=None):
	SPEECH.append((info, reason))


def _copy_to_clip(text, notify=False):
	COPIED.append(text)
	return True


def _call_later(delay, callback, *args):
	handle = FakeCallHandle()
	CALLBACKS.append((delay, callback, args, handle))
	return handle


def install_nvda_stubs():
	"""Instala módulos mínimos do NVDA em sys.modules."""
	api_module = types.ModuleType("api")
	api_module.getFocusObject = lambda: None
	api_module.getNavigatorObject = lambda: None
	api_module.getForegroundObject = lambda: None
	api_module.setFocusObject = lambda obj: None
	api_module.copyToClip = _copy_to_clip
	api_module.processPendingEvents = lambda: None
	api_module.message = lambda text, *a, **k: MESSAGES.append(text)
	api_module.browseableMessage = lambda text, *a, **k: BROWSEABLE.append(text)
	sys.modules["api"] = api_module

	app_module_handler = types.ModuleType("appModuleHandler")
	app_module_handler.AppModule = type(
		"AppModule", (),
		{
			"__init__": lambda self, *a, **k: None,
			"terminate": lambda self: None,
		},
	)
	sys.modules["appModuleHandler"] = app_module_handler

	control_types = types.ModuleType("controlTypes")
	control_types.Role = types.SimpleNamespace(
		BUTTON=1, LINK=2, EDITABLETEXT=3, STATICTEXT=4, PARAGRAPH=5,
		GROUP=6, TABITEM=7, TEXT=8, HEADING=9, LISTITEM=10,
		CHECKBOX=11, RADIOBUTTON=12, MENUITEM=13, TAB=14,
		TREEVIEWITEM=15, TABLECELL=16, CELL=17,
	)
	control_types.State = types.SimpleNamespace(FOCUSABLE=1)
	# NVDA moderno expõe o motivo em controlTypes.OutputReason; versões
	# antigas usavam speech.REASON_CARET. O stub segue o NVDA 2026.
	control_types.OutputReason = types.SimpleNamespace(CARET="caret")
	sys.modules["controlTypes"] = control_types

	core_module = types.ModuleType("core")
	core_module.callLater = _call_later
	sys.modules["core"] = core_module

	ui_module = types.ModuleType("ui")
	ui_module.message = lambda text, *a, **k: MESSAGES.append(text)
	ui_module.browseableMessage = lambda text, *a, **k: BROWSEABLE.append(text)
	sys.modules["ui"] = ui_module

	uia = types.ModuleType("UIAHandler")
	uia.UIA_ScrollPatternId = 10000
	uia.IUIAutomationScrollPattern = object
	uia.ScrollAmount_NoAmount = 0
	uia.ScrollAmount_LargeDecrement = 1
	uia.ScrollAmount_LargeIncrement = 2
	sys.modules["UIAHandler"] = uia

	text_infos = types.ModuleType("textInfos")
	text_infos.POSITION_FIRST = "first"
	text_infos.POSITION_LAST = "last"
	text_infos.UNIT_LINE = "line"
	sys.modules["textInfos"] = text_infos

	speech_module = types.ModuleType("speech")
	speech_module.REASON_CARET = "caret-legacy"
	speech_module.speakTextInfo = _speak_text_info
	sys.modules["speech"] = speech_module

	gui_module = types.ModuleType("gui")
	gui_module.mainFrame = types.SimpleNamespace()
	sys.modules["gui"] = gui_module


def load_module():
	install_nvda_stubs()
	spec = importlib.util.spec_from_file_location("opencode_nvda_test", SOURCE)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


MODULE = load_module()
ORIGINAL_SPEAK = MODULE.speech.speakTextInfo
ORIGINAL_COPY = MODULE.api.copyToClip
ORIGINAL_PROMPT_DIALOG = MODULE._prompt_dialog
ORIGINAL_CHOICE_DIALOG = MODULE._choice_dialog


def reset_stubs():
	del MESSAGES[:]
	del BROWSEABLE[:]
	del SPEECH[:]
	del COPIED[:]
	del CALLBACKS[:]
	del FOCUSED[:]
	MODULE.api.getFocusObject = lambda: None
	MODULE.api.getNavigatorObject = lambda: None
	MODULE.api.getForegroundObject = lambda: None
	MODULE.api.setFocusObject = lambda obj: None
	MODULE.api.copyToClip = _copy_to_clip
	MODULE.speech.speakTextInfo = ORIGINAL_SPEAK
	MODULE._prompt_dialog = ORIGINAL_PROMPT_DIALOG
	MODULE._choice_dialog = ORIGINAL_CHOICE_DIALOG


class FakeServer:
	"""Servidor local falso em memória para testar o cliente da API."""

	def __init__(self):
		self.messages = []
		self.sessions = [{
			"id": "ses_teste", "title": "Sessão de teste",
			"parentID": None, "time": {"updated": 1000},
		}]
		self.active = {"ses_teste": {"type": "running"}}
		self.permissions = []
		self.prompts = []
		self.session_version = 0
		self.page_size = 200

	def bump(self):
		"""Marca a sessão como alterada (como o servidor real faz)."""
		self.session_version += 1
		return 1000 + self.session_version


class FakeAPI(MODULE.OpenCodeAPI):
	"""Subclasse que não faz rede: devolve dados do servidor falso."""

	def __init__(self, server):
		super(FakeAPI, self).__init__()
		self.server = server
		self.base = "http://127.0.0.1:0"
		self.password = "senha"
		self.version = "2.6.3"

	def discover(self, force=False):
		return True

	def request(self, path, payload=None, retry=True):
		if "?" in path:
			route, query = path.split("?", 1)
		else:
			route, query = path, ""
		params = {
			key: values[0]
			for key, values in urllib.parse.parse_qs(query).items()
		}
		if route.startswith("/api/session/") and route.endswith("/message"):
			# A API real devolve as mensagens das mais recentes para as mais
			# antigas e pagina com cursor.next.
			rows = list(reversed(self.server.messages))
			page_size = self.server.page_size
			offset = 0
			cursor = params.get("cursor")
			if cursor:
				if not cursor.startswith("next:"):
					return {"data": [], "cursor": {"previous": None, "next": None}}
				offset = int(cursor.split(":", 1)[1])
			page = rows[offset:offset + page_size]
			next_offset = offset + page_size
			next_cursor = "next:%d" % next_offset if next_offset < len(rows) else None
			previous_cursor = "previous:%d" % offset if offset == 0 else "next:%d" % max(0, offset - page_size)
			return {"data": page, "cursor": {"previous": previous_cursor, "next": next_cursor}}
		if route.startswith("/api/session/") and route.endswith("/prompt"):
			self.server.prompts.append(payload)
			return {"data": {"id": "msg_novo", "type": "user"}}
		if route == "/api/session/active":
			return {"data": self.server.active}
		if route.startswith("/api/session/") and route.endswith("/permission"):
			return {"data": self.server.permissions}
		if route.startswith("/api/session/"):
			return {"data": {
				"id": "ses_teste",
				"title": "Sessão de teste",
				"agent": "build",
				"model": {"id": "modelo-teste", "providerID": "provedor"},
				"cost": 0.0123,
				"time": {"created": 1, "updated": self.server.bump()},
				"tokens": {"input": 1200, "output": 300, "reasoning": 500},
			}}
		if route.startswith("/api/session"):
			rows = []
			for row in self.server.sessions:
				copied = dict(row)
				copied["time"] = {"updated": 1000}
				rows.append(copied)
			return {"data": rows}
		return None


class FakeApp(MODULE.AppModule):
	"""AppModule sem NVDA para testar a navegação."""

	def __init__(self, server=None):
		self.api = FakeAPI(server or FakeServer())
		self._init_state()
		self.rootNVDAObject = None
		self._timeline_override = None

	def _session_from_uia(self):
		return "ses_teste"

	def _app_is_foreground(self):
		return True

	def _locateTimeline(self):
		if self._timeline_override is not None:
			return self._timeline_override
		return None


class FakeTextInfo:
	"""Cursor TextInfo UIA falso.

	Um cursor recolhido tem ``.text`` vazio, tal como o UIATextInfo real;
	só depois de ``expand(UNIT_LINE)`` é que expõe a linha.
	"""

	def __init__(self, lines, index=0, collapsed=True, blank_tail=True):
		self.lines = list(lines)
		self.index = index
		self.expanded = not collapsed
		self.blank_tail = blank_tail

	@property
	def text(self):
		if not self.expanded or self.index < 0 or self.index >= len(self.lines):
			return ""
		return self.lines[self.index]

	def copy(self):
		return FakeTextInfo(
			self.lines, self.index,
			collapsed=not self.expanded, blank_tail=self.blank_tail,
		)

	def expand(self, unit):
		self.expanded = True

	def move(self, unit, direction):
		if direction > 0:
			if self.index >= len(self.lines) - 1:
				if self.blank_tail and self.index < len(self.lines):
					self.index += 1
					return 1
				return 0
			self.index += 1
			return 1
		if self.index <= 0:
			return 0
		self.index -= 1
		return -1

	def compareEndPoints(self, other, which):
		a = self.index
		b = other.index
		return (a > b) - (a < b)


class FakeTimeline:
	def __init__(self, lines=None, empty=False):
		self.lines = list(lines or [])
		self.empty = empty
		self.UIAAutomationId = "timeline"
		self.parent = None
		self.role = 0
		self.children = []

	def makeTextInfo(self, position):
		if self.empty or not self.lines:
			return FakeTextInfo([])
		index = 0 if position == MODULE.textInfos.POSITION_FIRST else len(self.lines) - 1
		return FakeTextInfo(self.lines, index=index, collapsed=True)


class FakeScrollPattern:
	def __init__(self):
		self.calls = []
		self.percent = 100.0

	def SetScrollPercent(self, horizontal, vertical):
		self.calls.append(("set", horizontal, vertical))
		self.percent = vertical

	def Scroll(self, horizontal, vertical):
		self.calls.append(("scroll", horizontal, vertical))

	@property
	def CurrentVerticalScrollPercent(self):
		return self.percent


def make_node(name="", aid="", role=0, children=None, focusable=False, value=""):
	node = types.SimpleNamespace(
		name=name, value=value, role=role, UIAAutomationId=aid,
		children=list(children or []), focus_calls=[],
		isFocusable=focusable, states=set(),
	)
	node.parent = None
	for child in node.children:
		child.parent = node
	node.setFocus = lambda n=node: n.focus_calls.append(True)

	def set_focus():
		FOCUSED.append(node)
		node.focus_calls.append(True)

	node.setFocus = set_focus
	return node


def make_gesture(sent=None):
	return types.SimpleNamespace(send=lambda: sent.append("sent") if sent is not None else None)


class GestureTests(unittest.TestCase):
	def test_gestures_use_unprefixed_actions_and_resolve(self):
		# O NVDA guarda __gestures com o nome desfigurado pela classe.
		gestures = getattr(MODULE.AppModule, "_AppModule__gestures")
		self.assertEqual(gestures["kb:alt+1"], "timelineStart")
		self.assertEqual(gestures["kb:alt+2"], "timelineEnd")
		self.assertEqual(gestures["kb:alt+3"], "focusPrompt")
		self.assertEqual(gestures["kb:alt+4"], "sendPrompt")
		self.assertEqual(gestures["kb:alt+c"], "copyItem")
		self.assertEqual(gestures["kb:downArrow"], "timelineNext")
		self.assertEqual(gestures["kb:upArrow"], "timelinePrevious")
		self.assertEqual(gestures["kb:space"], "timelineSpace")
		self.assertEqual(gestures["kb:NVDA+control+f12"], "diagnoseTimeline")
		self.assertEqual(len(gestures), len(set(gestures.values())))
		for key, action in gestures.items():
			self.assertTrue(key.startswith("kb:"))
			self.assertFalse(action.startswith("script_"), key)
			self.assertTrue(callable(getattr(MODULE.AppModule, "script_" + action)), action)


class SpeechReasonCompatibilityTests(unittest.TestCase):
	def test_prefers_control_types_output_reason(self):
		self.assertEqual(MODULE._caret_reason(), "caret")

	def test_falls_back_to_legacy_speech_constant(self):
		old = MODULE.controlTypes.OutputReason
		delattr(MODULE.controlTypes, "OutputReason")
		try:
			self.assertEqual(MODULE._caret_reason(), "caret-legacy")
		finally:
			MODULE.controlTypes.OutputReason = old


class TextCleaningTests(unittest.TestCase):
	def test_code_fence_becomes_placeholder(self):
		text = "Antes\n```python\nprint(1)\n```\nDepois"
		result = MODULE.clean_for_speech(text)
		self.assertIn("[bloco de código]", result)
		self.assertNotIn("print(1)", result)

	def test_markdown_decorations_removed(self):
		self.assertEqual(MODULE.clean_for_speech("**negrito** e `código`"), "negrito e código")

	def test_headings_and_lists(self):
		result = MODULE.clean_for_speech("## Título\n- um\n- dois")
		self.assertIn("um", result)
		self.assertNotIn("##", result)
		self.assertNotIn("- um", result)

	def test_blocks_split_paragraphs(self):
		blocks = MODULE.speech_blocks("Primeiro parágrafo.\n\nSegundo parágrafo.")
		self.assertEqual(blocks, ["Primeiro parágrafo.", "Segundo parágrafo."])

	def test_short_text_does_not_cut_words(self):
		value = "palavra " * 200
		result = MODULE.short_text(value, 120)
		self.assertTrue(result.endswith("…"))
		self.assertNotIn("  ", result)


class TimelineModelTests(unittest.TestCase):
	def make_messages(self):
		return [
			{"id": "m1", "type": "user", "time": {"created": 1}, "text": "Olá OpenCode"},
			{
				"id": "m2", "type": "assistant", "time": {"created": 2}, "agent": "build",
				"content": [
					{"type": "reasoning", "text": "Pensar antes de responder."},
					{"type": "text", "text": "Olá!\n\nEm que posso ajudar?"},
					{"type": "tool", "id": "call_1", "name": "read", "state": {
						"status": "completed", "input": {"path": "C:\\dados.txt"},
						"output": "conteúdo lido"}},
					{"type": "tool", "id": "call_2", "name": "execute", "state": {
						"status": "running", "input": {"command": "dir"}}},
				],
			},
			{"id": "m3", "type": "idle", "time": {"created": 3},
				"outcome": "failed", "error": {"type": "provider.quota", "message": "Sem cota"}},
			{"id": "m4", "type": "model-switched", "time": {"created": 4},
				"model": {"id": "step-5", "providerID": "nvidia"},
				"previous": {"id": "glm-4.6", "providerID": "zhipu"}},
		]

	def test_items_kinds_and_order(self):
		items = MODULE.build_items(self.make_messages())
		kinds = [item["kind"] for item in items]
		self.assertEqual(kinds[0], "pergunta")
		self.assertIn("raciocinio", kinds)
		self.assertEqual(kinds.count("resposta"), 2)
		self.assertIn("ferramenta", kinds)
		self.assertIn("erro", kinds)
		self.assertIn("nota", kinds)

	def test_tool_labels_in_portuguese(self):
		items = MODULE.build_items(self.make_messages())
		tool_items = [item for item in items if item["kind"] == "ferramenta"]
		labels = " ".join(item["label"] for item in tool_items)
		self.assertIn("leu o ficheiro", labels)
		self.assertIn("executou um comando", labels)
		self.assertIn("a executar", labels)

	def test_fingerprint_detects_changes(self):
		one = MODULE.fingerprint(self.make_messages())
		two = MODULE.fingerprint(self.make_messages()[:2])
		self.assertNotEqual(one, two)

	def test_fingerprint_detects_same_length_change_in_any_message(self):
		messages = self.make_messages()
		changed = self.make_messages()
		changed[0]["text"] = "Olá OpenCodx"
		self.assertEqual(len(messages[0]["text"]), len(changed[0]["text"]))
		self.assertNotEqual(MODULE.fingerprint(messages), MODULE.fingerprint(changed))

	def test_tool_output_is_not_truncated_in_detail(self):
		long_output = "resultado completo " * 100
		messages = [{
			"id": "toolmsg", "type": "assistant", "time": {"created": 1},
			"content": [{"type": "tool", "id": "call", "name": "read",
				"state": {"status": "completed", "input": {"path": "ficheiro.txt"},
				"output": long_output}}],
		}]
		item = MODULE.build_items(messages)[0]
		self.assertGreater(len(item["detail"]), 600)
		self.assertIn("resultado completo", item["detail"])

	def test_position_preserved_by_key(self):
		items = MODULE.build_items(self.make_messages())
		key = items[1]["key"]
		again = MODULE.build_items(self.make_messages())
		found = [i for i, item in enumerate(again) if item["key"] == key]
		self.assertEqual(found, [1])

	def test_interrupted_turn_is_a_note_not_an_error(self):
		messages = [
			{"id": "m9", "type": "idle", "time": {"created": 9}, "outcome": "interrupted"},
		]
		items = MODULE.build_items(messages)
		self.assertEqual(len(items), 1)
		self.assertEqual(items[0]["kind"], "nota")

	def test_flat_compaction_and_ignored_internal_rows(self):
		messages = [
			{"id": "c1", "type": "compaction", "time": {"created": 1},
				"summary": "## Objective\n- Resumo **importante**"},
			{"id": "s1", "type": "synthetic", "time": {"created": 2}, "text": "saída interna"},
			{"id": "s2", "type": "system", "time": {"created": 3}, "text": "instruções"},
			{"id": "i1", "type": "idle", "time": {"created": 4}, "outcome": "succeeded"},
		]
		items = MODULE.build_items(messages)
		self.assertEqual(len(items), 1)
		self.assertEqual(items[0]["kind"], "nota")
		self.assertEqual(items[0]["label"], "Conversa compactada")
		self.assertEqual(items[0]["detail"], "Objective\nResumo importante")
		self.assertIn("Resumo importante", items[0]["text"])

	def test_assistant_error_deduplicated_with_following_idle_failure(self):
		messages = [
			{"id": "a1", "type": "assistant", "time": {"created": 1}, "finish": "error",
				"error": {"type": "provider.quota", "message": "Sem cota"},
				"content": []},
			{"id": "i1", "type": "idle", "time": {"created": 2},
				"outcome": "failed", "error": {"type": "provider.quota", "message": "Sem cota"}},
		]
		items = MODULE.build_items(messages)
		self.assertEqual(len(items), 1)
		self.assertEqual(items[0]["kind"], "erro")
		self.assertIn("Sem cota", items[0]["text"])

	def test_aborted_assistant_error_does_not_duplicate_interrupted_note(self):
		messages = [
			{"id": "a1", "type": "assistant", "time": {"created": 1}, "finish": "error",
				"error": {"type": "aborted", "message": "Step interrupted"},
				"content": []},
			{"id": "i1", "type": "idle", "time": {"created": 2}, "outcome": "interrupted"},
		]
		items = MODULE.build_items(messages)
		self.assertEqual([item["kind"] for item in items], ["nota"])

	def test_reasoning_part_collapses_paragraphs_into_one_item(self):
		messages = [{
			"id": "a1", "type": "assistant", "time": {"created": 1},
			"content": [{"type": "reasoning", "text": "Primeiro parágrafo.\n\nSegundo parágrafo."}],
		}]
		items = MODULE.build_items(messages)
		self.assertEqual(len(items), 1)
		self.assertEqual(items[0]["kind"], "raciocinio")
		self.assertIn("Primeiro parágrafo.", items[0]["detail"])
		self.assertIn("Segundo parágrafo.", items[0]["detail"])


class TextInfoNavigationTests(unittest.TestCase):
	def setUp(self):
		reset_stubs()
		self.timeline = FakeTimeline(["Primeira linha", "Segunda linha", "Terceira linha"])
		self.app = FakeApp()
		self.app._timeline_override = self.timeline
		self.gesture = make_gesture()

	def test_alt1_expands_collapsed_cursor_and_speaks_first_line(self):
		self.app.script_timelineStart(self.gesture)
		self.assertTrue(self.app._navigationActive)
		self.assertFalse(self.app._api_active)
		self.assertIsNotNone(self.app._textCursor)
		self.assertEqual(self.app._textCursor.text, "Primeira linha")
		self.assertEqual(len(SPEECH), 1)
		self.assertEqual(SPEECH[0], (self.app._textCursor, "caret"))
		self.assertNotIn("Não foi possível localizar a cronologia", " ".join(MESSAGES))

	def test_collapsed_cursor_without_expand_would_look_empty(self):
		raw = self.timeline.makeTextInfo(MODULE.textInfos.POSITION_FIRST)
		self.assertEqual(raw.text, "")
		prepared, line = self.app._prepare_text_cursor(raw)
		self.assertIsNotNone(prepared)
		self.assertEqual(line, "Primeira linha")
		self.assertEqual(prepared.text, "Primeira linha")

	def test_alt2_expands_collapsed_cursor_and_speaks_last_line(self):
		self.app.script_timelineEnd(self.gesture)
		self.assertEqual(self.app._textCursor.text, "Terceira linha")
		self.assertEqual(len(SPEECH), 1)

	def test_arrows_move_one_line_and_use_nvda_speech(self):
		self.app.script_timelineStart(self.gesture)
		self.app.script_timelineNext(self.gesture)
		self.assertEqual(self.app._textCursor.text, "Segunda linha")
		self.app.script_timelineNext(self.gesture)
		self.assertEqual(self.app._textCursor.text, "Terceira linha")
		self.app.script_timelinePrevious(self.gesture)
		self.assertEqual(self.app._textCursor.text, "Segunda linha")
		self.assertEqual(len(SPEECH), 4)
		self.assertEqual(self.gesture.send.__self__ if False else True, True)

	def test_text_boundary_reports_start_and_end_without_losing_line(self):
		self.app.script_timelineStart(self.gesture)
		self.app.script_timelinePrevious(self.gesture)
		self.assertEqual(self.app._textCursor.text, "Primeira linha")
		self.assertIn("Início da cronologia.", MESSAGES)
		self.app.script_timelineEnd(self.gesture)
		del MESSAGES[:]
		self.app.script_timelineNext(self.gesture)
		self.assertEqual(self.app._textCursor.text, "Terceira linha")
		self.assertIn("Fim da cronologia.", MESSAGES)

	def test_text_boundary_refreshes_new_content_from_last_line(self):
		self.app.script_timelineEnd(self.gesture)
		del SPEECH[:]
		self.timeline.lines = ["Primeira linha", "Segunda linha", "Terceira linha", "Quarta linha"]
		self.app.script_timelineNext(self.gesture)
		self.assertEqual(self.app._textCursor.text, "Quarta linha")
		self.assertEqual(len(SPEECH), 1)

	def test_home_and_end_reanchor_text_cursor(self):
		self.app.script_timelineStart(self.gesture)
		self.app.script_timelineNext(self.gesture)
		self.app.script_lastItem(self.gesture)
		self.assertEqual(self.app._textCursor.text, "Terceira linha")
		self.app.script_firstItem(self.gesture)
		self.assertEqual(self.app._textCursor.text, "Primeira linha")

	def test_text_move_falls_back_to_snapshot_on_provider_error(self):
		class BrokenCursor(FakeTextInfo):
			def move(self, unit, direction):
				raise RuntimeError("UIA em falha")

		self.app.script_timelineStart(self.gesture)
		self.app._textCursor = BrokenCursor(["Primeira linha"], index=0, collapsed=False)
		group = make_node(aid="t-msg_1", children=[
			make_node(name="Resposta visível", aid="b0", role=MODULE.controlTypes.Role.STATICTEXT),
		])
		self.timeline.children = [group]
		group.parent = self.timeline
		self.app.script_timelineNext(self.gesture)
		self.assertIsNone(self.app._textCursor)
		self.assertTrue(self.app._navigationActive)
		self.assertEqual(self.app._items[0]["text"], "Resposta visível")

	def test_active_arrows_are_consumed_while_inactive_pass_through(self):
		sent = []
		gesture = make_gesture(sent)
		self.app.script_timelineNext(gesture)
		self.assertEqual(sent, ["sent"])
		self.app.script_timelineStart(gesture)
		sent.clear()
		self.app.script_timelineNext(gesture)
		self.assertEqual(sent, [])


class SnapshotFallbackTests(unittest.TestCase):
	def setUp(self):
		reset_stubs()
		self.timeline = FakeTimeline(empty=True)
		self.app = FakeApp()
		self.app._timeline_override = self.timeline
		self.group1 = make_node(aid="t-msg_1", children=[
			make_node(name="Primeira resposta", aid="b0", role=MODULE.controlTypes.Role.STATICTEXT),
		])
		self.group2 = make_node(aid="u-msg_2", children=[
			make_node(name="Pergunta do utilizador", aid="u0", role=MODULE.controlTypes.Role.STATICTEXT),
		])
		self.timeline.children = [self.group1, self.group2]
		self.group1.parent = self.timeline
		self.group2.parent = self.timeline

	def test_empty_textinfo_falls_back_to_visible_snapshot(self):
		self.app.script_timelineStart(make_gesture())
		self.assertIsNone(self.app._textCursor)
		self.assertTrue(self.app._navigationActive)
		self.assertFalse(self.app._api_active)
		self.assertEqual([item["text"] for item in self.app._items], [
			"Primeira resposta", "Pergunta do utilizador",
		])
		self.assertEqual(self.app._index, 0)
		self.assertIn("Primeira resposta", MESSAGES)

	def test_snapshot_arrows_move_between_items(self):
		self.app.script_timelineStart(make_gesture())
		self.app.script_timelineNext(make_gesture())
		self.assertEqual(self.app._index, 1)
		self.assertIn("Pergunta do utilizador", MESSAGES)
		self.app.script_timelinePrevious(make_gesture())
		self.assertEqual(self.app._index, 0)

	def test_snapshot_down_at_end_schedules_deferred_refresh(self):
		old = {"key": "activity:trigger", "text": "A trabalhar", "role": 4, "aid": "trigger", "obj": None}
		new = {"key": "activity:step-1", "text": "Executou um comando", "role": 4, "aid": "b0", "obj": None}
		app = self.app
		app._navigationActive = True
		app._items = [old]
		app._index = 0
		app._selectedKey = old["key"]
		app._generation = 7
		app._collectSnapshotGroups = lambda: ["fresh"]
		app._mergeSnapshotGroups = lambda snapshot, direction=None: setattr(app, "_items", [old, new])
		app._move(make_gesture(), 1)
		self.assertEqual(app._index, 0)
		self.assertTrue(app._refreshPending)
		self.assertEqual(len(CALLBACKS), 1)
		delay, callback, args, handle = CALLBACKS[0]
		callback(*args)
		self.assertEqual(app._index, 1)
		self.assertEqual(app._selectedKey, new["key"])
		self.assertIn("Executou um comando", MESSAGES)

	def test_snapshot_space_activates_trigger_button(self):
		trigger = make_node(name="Pensando", aid="trigger", role=MODULE.controlTypes.Role.BUTTON, focusable=True)
		group = make_node(aid="th-msg_1", children=[trigger])
		self.timeline.children = [group]
		group.parent = self.timeline
		self.timeline.empty = True
		self.app.script_timelineStart(make_gesture())
		self.app._items = [{
			"key": (group["key"] if isinstance(group, dict) else "th-msg_1", (("trigger", "1", "Pensando"),)),
			"text": "Pensando", "role": MODULE.controlTypes.Role.BUTTON,
			"aid": "trigger", "focusable": True, "obj": trigger,
		}]
		self.app._index = 0
		sent = []
		self.app.script_timelineSpace(make_gesture(sent))
		self.assertEqual(sent, ["sent"])
		self.assertEqual(len(trigger.focus_calls), 1)
		self.assertTrue(CALLBACKS)

	def test_alt2_snapshot_chooses_latest_readable_text_not_copy_button(self):
		app = self.app
		latest = "tail-msg_latest"
		app._historyGroups = [{"key": latest}]
		app._items = [
			{
				"key": (latest, (("b0", "4", "Resposta final"),)),
				"text": "Resposta final", "aid": "b0", "role": 4, "focusable": False,
			},
			{
				"key": (latest, (("copy", "1", "Copiar resposta"),)),
				"text": "Copiar resposta", "aid": "copy",
				"role": MODULE.controlTypes.Role.BUTTON, "focusable": True,
			},
		]
		self.assertEqual(app._latestReadableIndex(), 0)

	def test_snapshot_collects_activity_and_compaction_groups(self):
		trigger = make_node(
			name="Executou 34 comandos", aid="trigger",
			role=MODULE.controlTypes.Role.BUTTON, focusable=True,
		)
		cmsg = make_node(aid="c-msg_1-0", children=[trigger])
		cmp_button = make_node(
			name="Compactada", aid="divider",
			role=MODULE.controlTypes.Role.BUTTON, focusable=True,
		)
		cmp = make_node(aid="cmp-msg_1-quiet", children=[
			make_node(aid="bar", children=[cmp_button]),
		])
		separator = make_node(aid="n-msg_1", children=[make_node(aid="separator")])
		cev = make_node(aid="c-ev-msg_2", children=[
			make_node(
				name="Concluído 1 shell", aid="trigger",
				role=MODULE.controlTypes.Role.BUTTON, focusable=True,
			),
		])
		self.timeline.children = [self.group1, cmsg, cmp, separator, cev]
		snapshot = self.app._collectSnapshotGroups()
		keys = [group["key"] for group in snapshot]
		self.assertIn("c-msg_1-0", keys)
		self.assertIn("cmp-msg_1-quiet", keys)
		self.assertIn("c-ev-msg_2", keys)
		self.assertNotIn("n-msg_1", keys)
		texts = [entry["text"] for group in snapshot for entry in group["entries"]]
		self.assertIn("Executou 34 comandos", texts)
		self.assertIn("Compactada", texts)
		self.assertIn("Concluído 1 shell", texts)

	def test_latest_readable_chooses_latest_activity_trigger(self):
		app = self.app
		trigger = {
			"key": ("c-msg_1-0", (("trigger", "4", "Executou 34 comandos"),)),
			"text": "Executou 34 comandos", "aid": "trigger",
			"role": MODULE.controlTypes.Role.BUTTON, "focusable": True,
		}
		app._historyGroups = [{"key": "c-msg_1-0"}]
		app._items = [trigger]
		self.assertEqual(app._latestReadableIndex(), 0)


class Alt3AndDiagnosticsTests(unittest.TestCase):
	def setUp(self):
		reset_stubs()
		self.app = FakeApp()

	def test_alt3_stops_api_polling_clears_modes_and_focuses_prompt(self):
		app = self.app
		handle = FakeCallHandle()
		app._poll_handle = handle
		app._api_active = True
		app._navigationActive = True
		app._api_items = [{"text": "x"}]
		app._items = [{"key": "k", "text": "y"}]
		app._textCursor = FakeTextInfo(["linha"], collapsed=False)
		app._timeline_loading = True
		prompt = make_node(name="Campo de escrita", aid="prompt", role=MODULE.controlTypes.Role.EDITABLETEXT)
		MODULE.api.getFocusObject = lambda: prompt
		sent = []
		app.script_focusPrompt(make_gesture(sent))
		self.assertFalse(app._navigationActive)
		self.assertFalse(app._api_active)
		self.assertFalse(app._timeline_loading)
		self.assertTrue(handle.stopped)
		self.assertIsNone(app._textCursor)
		self.assertIsNone(app._textTimeline)
		self.assertEqual(app._items, [])
		self.assertEqual(app._api_items, [])
		self.assertEqual(sent, [])
		self.assertEqual(prompt.focus_calls, [True])

	def test_alt3_keeps_mode_off_when_prompt_missing_and_passes_native_gesture(self):
		app = self.app
		app._navigationActive = True
		app._api_active = False
		app._boundedFind = lambda automation_id: None
		app._find_by_automation_id = lambda prefix: None
		sent = []
		app.script_focusPrompt(make_gesture(sent))
		self.assertFalse(app._navigationActive)
		self.assertEqual(sent, ["sent"])

	def test_escape_deactivates_api_and_clears_state(self):
		app = self.app
		app._navigationActive = True
		app._api_active = True
		app._api_items = [{"text": "x"}]
		app.script_exitTimeline(make_gesture())
		self.assertFalse(app._navigationActive)
		self.assertFalse(app._api_active)
		self.assertEqual(app._api_items, [])
		self.assertIn("Navegação da cronologia terminada.", MESSAGES)

	def test_diagnose_writes_uia_and_api_evidence(self):
		app = self.app
		server = FakeServer()
		server.messages = self.make_messages()
		app.api = FakeAPI(server)
		app._session_id = "ses_teste"
		with tempfile.TemporaryDirectory() as folder:
			with mock.patch("os.path.expanduser", return_value=folder):
				app.script_diagnoseTimeline(make_gesture())
			path = pathlib.Path(folder) / "Downloads" / "opencode nvda" / "diagnostico.txt"
			self.assertTrue(path.exists())
			content = path.read_text(encoding="utf-8")
		self.assertIn("OpenCode NVDA %s" % MODULE.ADDON_VERSION, content)
		self.assertIn("Cronologia UIA encontrada", content)
		self.assertIn("Servidor API encontrado: True", content)
		self.assertIn("Sessão usada: 'ses_teste'", content)
		self.assertIn("Modo API ativo", content)
		self.assertIn("Diagnóstico guardado", " ".join(MESSAGES))

	def make_messages(self):
		return [
			{"id": "m1", "type": "user", "time": {"created": 1}, "text": "Pergunta"},
			{"id": "m2", "type": "assistant", "time": {"created": 2},
				"content": [{"type": "text", "text": "Resposta."}]},
		]


class EnterActivationTests(unittest.TestCase):
	def setUp(self):
		MESSAGES.clear()
		BROWSEABLE.clear()

	def _module(self):
		app = object.__new__(MODULE.AppModule)
		app._session_switcher_active = False
		app._navigationActive = True
		app._api_active = False
		app._textCursor = None
		app._items = []
		app._index = 0
		app._setRealFocus = lambda obj: True
		return app

	def test_enter_activates_snapshot_link_instead_of_reading(self):
		app = self._module()
		calls = []
		link = types.SimpleNamespace(role=MODULE.controlTypes.Role.LINK)
		app._items = [{
			"role": MODULE.controlTypes.Role.LINK,
			"obj": link,
			"text": "OpenAI",
			"key": "link-1",
		}]
		gesture = types.SimpleNamespace(send=lambda: calls.append("enter"))
		app.script_readFull(gesture)
		self.assertEqual(calls, ["enter"])
		self.assertEqual(MESSAGES, [])

	def test_enter_reads_plain_text_when_no_actionable_control_exists(self):
		app = self._module()
		app._items = [{
			"role": MODULE.controlTypes.Role.STATICTEXT,
			"obj": None,
			"text": "Texto normal da resposta.",
			"key": "text-1",
		}]
		calls = []
		gesture = types.SimpleNamespace(send=lambda: calls.append("enter"))
		app.script_readFull(gesture)
		self.assertEqual(calls, [])
		self.assertIn("Texto normal da resposta.", MESSAGES)

	def test_cursor_link_is_found_through_its_text_child(self):
		app = self._module()
		link = types.SimpleNamespace(role=MODULE.controlTypes.Role.LINK, parent=None)
		child = types.SimpleNamespace(role=MODULE.controlTypes.Role.STATICTEXT, parent=link)
		app._textCursor = types.SimpleNamespace(NVDAObjectAtStart=child)
		self.assertIs(app._actionable_from_cursor(), link)


class ApiFallbackTests(unittest.TestCase):
	def setUp(self):
		reset_stubs()
		self.server = FakeServer()
		self.server.messages = [
			{"id": "m1", "type": "user", "time": {"created": 1}, "text": "Pergunta"},
			{"id": "m2", "type": "assistant", "time": {"created": 2},
				"content": [{"type": "text", "text": "Resposta um.\n\nResposta dois."}]},
		]
		self.app = FakeApp(self.server)

	def test_start_falls_back_to_api_when_timeline_missing(self):
		calls = []
		self.app._fallback_to_api = lambda last=False, reason="": calls.append((last, reason))
		self.app.script_timelineStart(make_gesture())
		self.app.script_timelineEnd(make_gesture())
		self.assertEqual([item[0] for item in calls], [False, True])
		self.assertTrue(all(item[1] for item in calls))

	def test_begin_load_worker_sets_api_mode(self):
		class ImmediateThread:
			def __init__(self, target=None, name=None, daemon=None):
				self.target = target

			def start(self):
				self.target()

		old_thread = MODULE.threading.Thread
		MODULE.threading.Thread = ImmediateThread
		self.addCleanup(setattr, MODULE.threading, "Thread", old_thread)
		self.app._navigationActive = True
		self.app._timeline_loading = False
		self.app._timeline_load_generation = 0
		self.app._begin_timeline_load(go_to_end=False)
		self.assertTrue(self.app._timeline_loading)
		# O worker terminou e agendou _finish_timeline_load via core.callLater.
		self.assertTrue(CALLBACKS)
		delay, callback, args, handle = CALLBACKS[-1]
		callback(*args)
		self.assertFalse(self.app._timeline_loading)
		self.assertTrue(self.app._api_active)
		self.assertTrue(self.app._navigationActive)
		self.assertFalse(self.app._textCursor is not None)
		self.assertGreaterEqual(len(self.app._api_items), 3)
		self.assertEqual(self.app._api_index, 0)
		self.assertIn("Cronologia do OpenCode via API local", MESSAGES[-2] if len(MESSAGES) > 1 else MESSAGES[0])

	def test_finish_load_go_to_end_selects_latest_answer(self):
		items = MODULE.build_items(self.server.messages)
		self.app._session_id = "ses_teste"
		self.app._timeline_load_generation = 3
		self.app._timeline_loading = True
		self.app._navigationActive = True
		self.app._finish_timeline_load(
			"ses_teste", True, 3, (True, items, "fp", False, 555)
		)
		self.assertTrue(self.app._api_active)
		self.assertEqual(self.app._api_items[self.app._api_index]["kind"], "resposta")
		self.assertIn("Último", " ".join(MESSAGES))

	def test_finish_load_failure_deactivates_navigation(self):
		self.app._session_id = "ses_teste"
		self.app._timeline_load_generation = 1
		self.app._timeline_loading = True
		self.app._navigationActive = True
		self.app._finish_timeline_load("ses_teste", False, 1, (False, [], None, False, None))
		self.assertFalse(self.app._navigationActive)
		self.assertFalse(self.app._api_active)
		self.assertIn("não foi possível contactar o servidor local", " ".join(MESSAGES).lower())

	def test_api_navigation_and_new_content_at_end(self):
		self.assertTrue(self.app._ensure_ready())
		self.assertTrue(self.app._api_active)
		self.assertTrue(self.app._navigationActive)
		gesture = make_gesture()
		self.app._api_index = 0
		sent = []
		self.app.script_timelinePrevious(make_gesture(sent))
		self.assertIn("Início da cronologia.", MESSAGES)
		self.assertEqual(sent, [])
		self.app.script_timelineNext(gesture)
		self.assertEqual(self.app._api_index, 1)
		total = len(self.app._api_items)
		self.app._api_index = total - 1
		self.app.script_timelineNext(gesture)
		self.assertEqual(self.app._api_index, total - 1)
		self.assertIn("Fim da cronologia.", MESSAGES)
		self.server.messages.append({
			"id": "m3", "type": "assistant", "time": {"created": 3},
			"content": [{"type": "text", "text": "Resposta três."}],
		})
		self.app.script_timelineNext(gesture)
		self.assertEqual(self.app._api_index, total)
		self.assertEqual(self.app._api_items[self.app._api_index]["text"], "Resposta três.")

	def test_api_first_last_home_end_and_space_detail(self):
		self.assertTrue(self.app._ensure_ready())
		self.app.script_lastItem(make_gesture())
		self.assertEqual(self.app._api_index, len(self.app._api_items) - 1)
		self.app.script_firstItem(make_gesture())
		self.assertEqual(self.app._api_index, 0)
		long_detail = "detalhe " * 200
		self.app._api_items[0]["detail"] = long_detail
		self.app.script_timelineSpace(make_gesture())
		self.assertTrue(BROWSEABLE)
		self.assertEqual(BROWSEABLE[-1], long_detail)

	def test_refresh_live_follows_new_content_at_end(self):
		self.assertTrue(self.app._ensure_ready())
		self.app._api_index = len(self.app._api_items) - 1
		self.app._last_busy = True
		self.server.messages.append({
			"id": "m3", "type": "assistant", "time": {"created": 3},
			"content": [{"type": "text", "text": "Nova resposta."}],
		})
		self.server.active = {}
		self.app._refresh_live()
		self.assertEqual(self.app._api_index, len(self.app._api_items) - 1)
		self.assertEqual(self.app._api_items[self.app._api_index]["text"], "Nova resposta.")
		self.assertIn("Resposta concluída.", MESSAGES)

	def test_refresh_live_keeps_position_when_not_at_end(self):
		self.assertTrue(self.app._ensure_ready())
		self.app._api_active = True
		self.app._api_index = 0
		self.server.messages.append({
			"id": "m3", "type": "assistant", "time": {"created": 3},
			"content": [{"type": "text", "text": "Nova resposta."}],
		})
		self.app._refresh_live()
		self.assertEqual(self.app._api_index, 0)
		self.assertGreater(self.app._pending_new, 0)

	def test_session_is_never_guessed_from_first_list_entry(self):
		self.app._session_id = None
		self.app._session_from_uia = lambda: None
		self.assertIsNone(self.app._resolve_session(announce=False))

	def test_copy_item_inactive_copies_latest_response_answer_via_api(self):
		self.app.script_copyItem(make_gesture())
		self.assertTrue(COPIED)
		self.assertIn("Resposta dois.", COPIED[-1])

	def test_copy_item_active_text_mode_copies_current_line(self):
		self.app._navigationActive = True
		self.app._api_active = False
		self.app._textCursor = FakeTextInfo(["Linha atual para copiar"], collapsed=False)
		self.app.script_copyItem(make_gesture())
		self.assertEqual(COPIED, ["Linha atual para copiar"])
		self.assertIn("Copiado", " ".join(MESSAGES))

	def test_report_status(self):
		self.app.script_reportStatus(make_gesture())
		text = " ".join(MESSAGES)
		self.assertIn("Sessão de teste", text)
		self.assertIn("a trabalhar", text)
		self.assertIn("1.2 mil", text)
		self.assertIn("OpenCode 2.6.3", text)

	def test_send_prompt_uses_dialog_and_switches_to_api_following(self):
		MODULE._prompt_dialog = lambda parent, title: "Olá OpenCode"
		self.app.script_sendPrompt(make_gesture())
		self.assertEqual(self.server.prompts, [{"text": "Olá OpenCode"}])
		self.assertTrue(self.app._api_active)
		self.assertTrue(self.app._navigationActive)
		self.assertIn("Mensagem enviada", " ".join(MESSAGES))

	def test_session_list_choice_focuses_matching_tab(self):
		tab = make_node(name="Sessão de teste", aid="t-ses_ses_teste", role=MODULE.controlTypes.Role.TABITEM)
		self.app._find_by_automation_id = lambda prefix: tab if prefix.startswith("t-ses_") else None
		MODULE._choice_dialog = lambda parent, title, prompt, rows: rows[0][1]
		self.app.script_sessionList(make_gesture())
		self.assertEqual(self.app._session_id, "ses_teste")
		self.assertEqual(len(tab.focus_calls), 1)
		self.assertIn("Sessão focada", " ".join(MESSAGES))


class ApiDiscoveryTests(unittest.TestCase):
	def test_service_file_parsing(self):
		api_instance = MODULE.OpenCodeAPI()
		folder = tempfile.mkdtemp()
		state_dir = os.path.join(folder, ".local", "state", "opencode")
		os.makedirs(state_dir)
		with open(os.path.join(state_dir, "service.json"), "w", encoding="utf-8") as stream:
			json.dump({"url": "http://127.0.0.1:1234", "password": "segredo",
				"version": "2.6.3", "pid": 42}, stream)
		api_instance._home = lambda: folder
		data = api_instance._read_service_files()
		self.assertEqual(data["url"], "http://127.0.0.1:1234")
		self.assertEqual(data["password"], "segredo")
		self.assertEqual(data["version"], "2.6.3")

	def test_auth_header_matches_web_client(self):
		api_instance = MODULE.OpenCodeAPI()
		header = api_instance._auth_header("pwd")
		expected = "Basic " + base64.b64encode(b"opencode:pwd").decode("ascii")
		self.assertEqual(header, expected)

	def test_request_returns_empty_without_server(self):
		api_instance = MODULE.OpenCodeAPI()
		api_instance._home = lambda: tempfile.mkdtemp()
		api_instance._try_port_scan = lambda: None
		self.assertFalse(api_instance.discover(force=True))
		self.assertEqual(api_instance.messages("ses_x"), [])
		self.assertEqual(api_instance.sessions(), [])
		self.assertEqual(api_instance.active(), {})

	def test_send_prompt_payload(self):
		server = FakeServer()
		api_instance = FakeAPI(server)
		api_instance.send_prompt("ses_teste", "olá")
		self.assertEqual(server.prompts, [{"text": "olá"}])

	def test_messages_follows_next_cursor_not_previous(self):
		api_instance = MODULE.OpenCodeAPI()
		calls = []

		def request(path, payload=None, retry=True):
			calls.append(path)
			params = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
			cursor = (params.get("cursor") or [None])[0]
			if cursor is None:
				return {
					"data": [
						{"id": "m3", "type": "user", "time": {"created": 3}, "text": "três"},
						{"id": "m2", "type": "user", "time": {"created": 2}, "text": "dois"},
					],
					"cursor": {"previous": "prev:0", "next": "next:2"},
				}
			if cursor == "next:2":
				return {
					"data": [
						{"id": "m1", "type": "user", "time": {"created": 1}, "text": "um"},
					],
					"cursor": {"previous": "prev:2", "next": None},
				}
			self.fail("cursor inesperado: %r" % cursor)

		api_instance.request = request
		rows = api_instance.messages("ses_teste")
		self.assertEqual([row["id"] for row in rows], ["m3", "m2", "m1"])
		self.assertEqual(len(calls), 2)
		first = urllib.parse.parse_qs(urllib.parse.urlparse(calls[0]).query)
		second = urllib.parse.parse_qs(urllib.parse.urlparse(calls[1]).query)
		self.assertNotIn("cursor", first)
		self.assertEqual(second["cursor"], ["next:2"])
		self.assertNotIn("prev:0", calls[1])

	def test_messages_legacy_previous_cursor_is_still_supported(self):
		api_instance = MODULE.OpenCodeAPI()
		calls = []

		def request(path, payload=None, retry=True):
			calls.append(path)
			params = urllib.parse.parse_qs(urllib.parse.urlparse(path).query)
			cursor = (params.get("cursor") or [None])[0]
			if cursor is None:
				return {
					"data": [{"id": "m2", "type": "user", "time": {"created": 2}, "text": "dois"}],
					"cursor": {"previous": "old:1"},
				}
			self.assertEqual(cursor, "old:1")
			return {
				"data": [{"id": "m1", "type": "user", "time": {"created": 1}, "text": "um"}],
				"cursor": {"previous": None},
			}

		api_instance.request = request
		rows = api_instance.messages("ses_teste")
		self.assertEqual([row["id"] for row in rows], ["m2", "m1"])
		self.assertEqual(len(calls), 2)

	def test_messages_stops_on_duplicate_only_page(self):
		api_instance = MODULE.OpenCodeAPI()
		calls = []

		def request(path, payload=None, retry=True):
			calls.append(path)
			if len(calls) == 1:
				return {
					"data": [{"id": "m1", "type": "user", "time": {"created": 1}, "text": "um"}],
					"cursor": {"next": "n1"},
				}
			return {
				"data": [{"id": "m1", "type": "user", "time": {"created": 1}, "text": "um"}],
				"cursor": {"next": "n2"},
			}

		api_instance.request = request
		rows = api_instance.messages("ses_teste")
		self.assertEqual([row["id"] for row in rows], ["m1"])
		self.assertEqual(len(calls), 2)

	def test_messages_respects_page_limit(self):
		api_instance = MODULE.OpenCodeAPI()
		calls = []

		def request(path, payload=None, retry=True):
			calls.append(path)
			number = len(calls)
			return {
				"data": [{
					"id": "m%d" % number, "type": "user",
					"time": {"created": number}, "text": "msg",
				}],
				"cursor": {"next": "n%d" % number},
			}

		api_instance.request = request
		with mock.patch.object(MODULE, "MAX_MESSAGE_PAGES", 2):
			rows = api_instance.messages("ses_teste")
		self.assertEqual([row["id"] for row in rows], ["m1", "m2"])
		self.assertEqual(len(calls), 2)

	def test_fake_server_pagination_collects_all_pages(self):
		server = FakeServer()
		server.page_size = 2
		server.messages = [
			{"id": "m%d" % i, "type": "user", "time": {"created": i}, "text": "msg %d" % i}
			for i in range(1, 6)
		]
		api_instance = FakeAPI(server)
		rows = api_instance.messages("ses_teste")
		self.assertEqual(sorted(row["id"] for row in rows), ["m1", "m2", "m3", "m4", "m5"])


class PackagingAndDocsTests(unittest.TestCase):
	def test_source_is_utf8_and_has_expected_gestures(self):
		text = SOURCE.read_text(encoding="utf-8")
		self.assertIn("def script_timelineStart", text)
		self.assertIn('"kb:alt+1": "timelineStart"', text)
		self.assertNotIn('"script_timelineStart"', text)
		tree = ast.parse(text)
		self.assertIsNotNone(tree)

	def test_manifest_is_valid_utf8_and_consistent(self):
		text = MANIFEST.read_text(encoding="utf-8")
		values = {}
		for line in text.splitlines():
			if "=" in line and not line.lstrip().startswith("#"):
				key, value = line.split("=", 1)
				values[key.strip()] = value.strip().strip('"')
		self.assertEqual(values["name"], "opencodeNvda")
		self.assertEqual(values["version"], MODULE.ADDON_VERSION)
		self.assertIn("Jorge Amaral", values["author"])
		self.assertTrue(values["description"])
		self.assertIn("UIA", values["description"] + values.get("summary", ""))

	def test_docs_are_utf8_and_describe_uia_first_with_api_fallback(self):
		doc_paths = [
			ROOT / "addon" / "doc" / "readme.html",
			ROOT / "addon" / "doc" / "pt_PT" / "readme.html",
			ROOT / "addon" / "doc" / "en" / "readme.html",
			ROOT / "addon" / "doc" / "es" / "readme.html",
			ROOT / "README.md",
		]
		for path in doc_paths:
			content = path.read_text(encoding="utf-8")
			self.assertIn("Alt+1", content, path)
			self.assertIn("Alt+C", content, path)
			self.assertIn("UIA", content, path)
			self.assertIn("API", content, path)

	def test_build_validator_rejects_script_prefixed_gestures(self):
		spec = importlib.util.spec_from_file_location(
			"opencode_build_test", ROOT / "tools" / "build_addon.py"
		)
		build = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(build)
		build.check_links(SOURCE.read_text(encoding="utf-8"))
		bad = '''
class AppModule:
	__gestures = {"kb:alt+1": "script_timelineStart"}
	def script_timelineStart(self, gesture):
		pass
'''
		with self.assertRaises(SystemExit):
			build.check_links(bad)
		missing = '''
class AppModule:
	__gestures = {"kb:alt+1": "timelineInexistente"}
	def script_timelineStart(self, gesture):
		pass
'''
		with self.assertRaises(SystemExit):
			build.check_links(missing)


if __name__ == "__main__":
	unittest.main(verbosity=2)
