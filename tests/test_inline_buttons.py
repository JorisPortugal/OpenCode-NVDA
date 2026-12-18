# -*- coding: utf-8 -*-
"""Testes dos botões intercalados na cronologia (OpenCode NVDA 2.2.0).

Cobrem geometria UIA simulada, anúncio localizado, Espaço via
ExpandCollapsePattern, leitura imediata após expansão, transições entre
texto/conteúdo interno/texto seguinte, limites, caixa de escrita,
não interferência e ausência de pesquisas da árvore a cada tecla.

Correr com:  python -X utf8 tests/test_inline_buttons.py
"""

import importlib.util
import sys
import types
import unittest


ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
SOURCE = ROOT / "addon" / "appModules" / "opencode-desktop.py"

MESSAGES = []
SPEECH = []
COPIED = []
CALLBACKS = []
FOCUSED = []
SENT = []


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
    api_module = types.ModuleType("api")
    api_module.getFocusObject = lambda: None
    api_module.getNavigatorObject = lambda: None
    api_module.getForegroundObject = lambda: None
    api_module.setFocusObject = lambda obj: None
    api_module.copyToClip = _copy_to_clip
    api_module.processPendingEvents = lambda: None
    api_module.message = lambda text, *a, **k: MESSAGES.append(text)
    api_module.browseableMessage = lambda text, *a, **k: MESSAGES.append(text)
    sys.modules["api"] = api_module

    app_module_handler = types.ModuleType("appModuleHandler")
    app_module_handler.AppModule = type(
        "AppModule", (), {
            "__init__": lambda self, *a, **k: None,
            "terminate": lambda self: None,
        }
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
    control_types.OutputReason = types.SimpleNamespace(CARET="caret")
    sys.modules["controlTypes"] = control_types

    core_module = types.ModuleType("core")
    core_module.callLater = _call_later
    sys.modules["core"] = core_module

    ui_module = types.ModuleType("ui")
    ui_module.message = lambda text, *a, **k: MESSAGES.append(text)
    ui_module.browseableMessage = lambda text, *a, **k: MESSAGES.append(text)
    sys.modules["ui"] = ui_module

    uia = types.ModuleType("UIAHandler")
    uia.UIA_ScrollPatternId = 10000
    uia.IUIAutomationScrollPattern = object
    uia.ScrollAmount_NoAmount = 0
    uia.ScrollAmount_LargeDecrement = 1
    uia.ScrollAmount_LargeIncrement = 2
    uia.UIA_ExpandCollapsePatternId = 10005
    uia.IUIAutomationExpandCollapsePattern = object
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
    spec = importlib.util.spec_from_file_location("opencode_nvda_inline_test", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MODULE = load_module()


def reset_stubs():
    del MESSAGES[:]
    del SPEECH[:]
    del COPIED[:]
    del CALLBACKS[:]
    del FOCUSED[:]
    del SENT[:]
    MODULE.api.getFocusObject = lambda: None
    MODULE.api.getForegroundObject = lambda: None
    MODULE.api.copyToClip = _copy_to_clip


class ScanCounter:
    def __init__(self):
        self.node_reads = 0
        self.timeline_reads = 0


class FakePattern:
    def __init__(self, button):
        self.button = button
        self.expand_calls = 0
        self.collapse_calls = 0

    @property
    def CurrentExpandCollapseState(self):
        return self.button.state

    def QueryInterface(self, interface):
        return self

    def Expand(self):
        self.expand_calls += 1
        if self.button.fail_expand:
            raise RuntimeError("Expande falhou")
        if self.button.state == 3:
            return
        self.button.set_state(1)

    def Collapse(self):
        self.collapse_calls += 1
        if self.button.fail_collapse:
            raise RuntimeError("Recolher falhou")
        if self.button.state == 3:
            return
        self.button.set_state(0)


class FakeElement:
    def __init__(self, button):
        self.button = button

    def GetCurrentPattern(self, pattern_id):
        if pattern_id == MODULE.UIAHandler.UIA_ExpandCollapsePatternId:
            return self.button.pattern
        return None


class FakeButtonNode:
    def __init__(
        self, name, aid="trigger", state=0, location=(452, 0, 1044, 42),
        has_pattern=True, on_state_change=None, role=None,
    ):
        self.name = name
        self.UIAAutomationId = aid
        self.role = role if role is not None else MODULE.controlTypes.Role.BUTTON
        self.state = state
        self.location = location
        self.parent = None
        self.children = []
        self.focus_calls = []
        self.has_pattern = has_pattern
        self.pattern = FakePattern(self) if has_pattern else None
        self.UIAElement = FakeElement(self)
        self.on_state_change = on_state_change
        self.fail_expand = False
        self.fail_collapse = False
        self.location_reads = 0

    def set_state(self, state):
        self.state = state
        if self.on_state_change is not None:
            self.on_state_change(self)

    def setFocus(self):
        self.focus_calls.append(True)
        FOCUSED.append(self)


class FakeGroupNode:
    def __init__(self, aid, children, counter, name="", role=None):
        self.UIAAutomationId = aid
        self.name = name
        self.role = role if role is not None else MODULE.controlTypes.Role.GROUP
        self._children = list(children)
        self.counter = counter
        self.parent = None
        for child in self._children:
            child.parent = self

    @property
    def children(self):
        self.counter.node_reads += 1
        return list(self._children)


class FakeTextNode:
    def __init__(self, name, counter):
        self.name = name
        self.UIAAutomationId = "b0"
        self.role = MODULE.controlTypes.Role.STATICTEXT
        self._children = []
        self.counter = counter
        self.parent = None
        self.location = None

    @property
    def children(self):
        self.counter.node_reads += 1
        return list(self._children)


class FakeTextRange:
    def __init__(self, info):
        self.info = info

    def GetBoundingRectangles(self):
        if not getattr(self.info.doc, "raw_only", False):
            return []
        if not self.info.expanded or not (0 <= self.info.index < len(self.info.doc.rects)):
            return []
        values = []
        for left, top, width, height in self.info.doc.rects[self.info.index] or []:
            values.extend([float(left), float(top), float(width), float(height)])
        return values

    def GetChildren(self):
        return []


class FakeTextInfo:
    def __init__(self, doc, index=0, expanded=False):
        self.doc = doc
        self.index = index
        self.expanded = expanded
        self._rangeObj = FakeTextRange(self)

    @property
    def text(self):
        if not self.expanded or self.index < 0 or self.index >= len(self.doc.lines):
            return ""
        return self.doc.lines[self.index]

    def copy(self):
        return FakeTextInfo(self.doc, self.index, expanded=self.expanded)

    def expand(self, unit):
        self.expanded = True

    def move(self, unit, direction):
        if direction > 0:
            if self.index >= len(self.doc.lines) - 1:
                return 0
            self.index += 1
            return 1
        if self.index <= 0:
            return 0
        self.index -= 1
        return -1

    def compareEndPoints(self, other, which):
        return (self.index > other.index) - (self.index < other.index)

    @property
    def boundingRects(self):
        if getattr(self.doc, "raw_only", False):
            raise AttributeError("boundingRects indisponível neste teste")
        if not self.expanded or self.index < 0 or self.index >= len(self.doc.rects):
            return []
        return [tuple(rect) for rect in (self.doc.rects[self.index] or [])]


class FakeRichDoc:
    def __init__(self):
        self.lines = []
        self.rects = []
        self.raw_only = False

    def makeTextInfo(self, position):
        if not self.lines:
            return FakeTextInfo(self, 0, expanded=False)
        index = 0 if position == MODULE.textInfos.POSITION_FIRST else len(self.lines) - 1
        return FakeTextInfo(self, index, expanded=False)


class FakeRichTimeline:
    def __init__(self, doc, counter):
        self.doc = doc
        self.counter = counter
        self._groups = []
        self.UIAAutomationId = "timeline"
        self.role = 0
        self.name = "conteúdo rolável"
        self.parent = None
        self.focus_calls = []

    @property
    def children(self):
        self.counter.timeline_reads += 1
        self.counter.node_reads += 1
        return list(self._groups)

    def setFocus(self):
        self.focus_calls.append(True)

    def makeTextInfo(self, position):
        return self.doc.makeTextInfo(position)


class FakeApp(MODULE.AppModule):
    def __init__(self):
        self.api = MODULE.OpenCodeAPI()
        self._init_state()
        self.rootNVDAObject = None
        self._timeline_override = None

    def _session_from_uia(self):
        return "ses_teste"

    def _app_is_foreground(self):
        return True

    def _locateTimeline(self):
        return self._timeline_override


class RichScenario:
    """Cronologia simulada com texto, botão no meio, botão no fim e opcionais no início."""

    LINE_PREFIX = "Linha inicial da conversa."
    INNER = [
        "Primeiro parágrafo do raciocínio.",
        "Segundo parágrafo do raciocínio.",
        "Terceiro parágrafo do raciocínio.",
    ]
    AFTER = [
        "Primeira linha depois do botão.",
        "Segunda linha depois do botão.",
        "Última linha da conversa.",
    ]

    def __init__(self, start_buttons=(), with_end=True, reason_state=0):
        self.counter = ScanCounter()
        self.doc = FakeRichDoc()
        self.timeline = FakeRichTimeline(self.doc, self.counter)
        self.reason_expanded = reason_state == 1
        self.extra = []
        self.reason = FakeButtonNode(
            "Raciocínio 16s",
            aid="trigger",
            state=reason_state,
            location=(452, 140, 1044, 42),
            on_state_change=self._reason_changed,
        )
        self.end = FakeButtonNode(
            "Executou 5 comandos", aid="trigger", state=0, location=(452, 999, 1044, 42)
        )
        self.start_buttons = []
        top = 10
        for name, aid in start_buttons:
            self.start_buttons.append(FakeButtonNode(name, aid=aid, state=0, location=(452, top, 1044, 24)))
            top += 30
        # start_buttons[0] é o botão mais acima (menor y).
        self.rebuild()
        groups = []
        if self.start_buttons:
            ordered_starts = sorted(self.start_buttons, key=lambda node: node.location[1])
            groups.append(FakeGroupNode("cmp-msg_start", ordered_starts, self.counter))
        head = FakeGroupNode("head", [self.reason], self.counter)
        rmsg = FakeGroupNode("r-msg_1", [head], self.counter)
        groups.append(FakeGroupNode("th-msg_1", [rmsg], self.counter))
        if with_end:
            text_group = FakeGroupNode("t-msg_1", [FakeTextNode("texto", self.counter)], self.counter)
            groups.append(text_group)
            groups.append(FakeGroupNode("c-msg_end", [self.end], self.counter))
        self.timeline._groups = groups
        self.with_end = with_end

    def _reason_changed(self, button):
        self.reason_expanded = button.state == 1
        self.rebuild()

    def rebuild(self):
        lines = [self.LINE_PREFIX]
        rects = [[(452, 100, 900, 30)]]
        next_y = 190
        if self.reason_expanded:
            for text in self.INNER:
                lines.append(text)
                rects.append([(473, next_y, 800, 30)])
                next_y += 35
        for text in self.AFTER:
            lines.append(text)
            rects.append([(452, next_y, 900, 30)])
            next_y += 35
        # O botão final fica depois do texto AFTER e antes de conteúdo novo.
        self.end.location = (452, next_y + 10, 1044, 42)
        extra_y = next_y + 70
        for text in self.extra:
            lines.append(text)
            rects.append([(452, extra_y, 900, 30)])
            extra_y += 35
        self.doc.lines = lines
        self.doc.rects = rects

    def add_line(self, text):
        self.extra.append(text)
        self.rebuild()


def make_gesture(sent=None):
    return types.SimpleNamespace(send=lambda: (sent if sent is not None else SENT).append("sent"))


class InlineButtonTraversalTests(unittest.TestCase):
    def setUp(self):
        reset_stubs()
        self.scenario = RichScenario()
        self.app = FakeApp()
        self.app._timeline_override = self.scenario.timeline
        self.gesture = make_gesture()

    def last_message(self):
        return MESSAGES[-1] if MESSAGES else ""

    def last_speech(self):
        return SPEECH[-1][0].text if SPEECH else ""

    def start(self):
        self.app.script_timelineStart(self.gesture)

    def test_alt1_speaks_first_line_and_moves_onto_middle_button_with_full_announcement(self):
        self.start()
        self.assertEqual(self.last_speech(), self.scenario.LINE_PREFIX)
        self.assertIsNone(self.app._inlineCurrent)
        self.app.script_timelineNext(self.gesture)
        self.assertIsNotNone(self.app._inlineCurrent)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.reason)
        self.assertEqual(
            self.last_message(),
            "Raciocínio, 16 segundos, botão, recolhido",
        )
        # O cursor lógico mantém-se na linha anterior e não fala texto novo.
        self.assertEqual(self.last_speech(), self.scenario.LINE_PREFIX)
        # Setas estabilizam a posição (baixo sobre o botão continua no botão).
        self.app.script_timelineNext(self.gesture)
        # Aqui já sai do botão para o texto seguinte; validamos na volta.
        self.assertEqual(self.last_speech(), self.scenario.AFTER[0])
        self.assertIsNone(self.app._inlineCurrent)
        self.app.script_timelinePrevious(self.gesture)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.reason)
        self.assertEqual(self.last_message(), "Raciocínio, 16 segundos, botão, recolhido")
        self.app.script_timelinePrevious(self.gesture)
        self.assertIsNone(self.app._inlineCurrent)
        self.assertEqual(self.last_speech(), self.scenario.LINE_PREFIX)

    def test_space_expands_via_pattern_without_focus_and_next_down_reads_new_content_immediately(self):
        self.start()
        self.app.script_timelineNext(self.gesture)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.reason)
        self.assertEqual(self.scenario.reason.pattern.expand_calls, 0)
        self.assertEqual(MODULE.controlTypes.Role.BUTTON, self.scenario.reason.role)
        speech_before = len(SPEECH)
        self.app.script_timelineSpace(self.gesture)
        pattern = self.scenario.reason.pattern
        self.assertEqual(pattern.expand_calls, 1)
        self.assertEqual(pattern.collapse_calls, 0)
        self.assertEqual(self.scenario.reason.state, 1)
        self.assertEqual(self.last_message(), "Raciocínio, 16 segundos, botão, expandido")
        self.assertEqual(FOCUSED, [])
        self.assertEqual(self.scenario.reason.focus_calls, [])
        self.assertEqual(SENT, [])
        self.assertEqual(len(SPEECH), speech_before)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.reason)
        # A próxima seta para baixo lê imediatamente o primeiro parágrafo revelado.
        self.app.script_timelineNext(self.gesture)
        self.assertIsNone(self.app._inlineCurrent)
        self.assertEqual(self.last_speech(), self.scenario.INNER[0])
        self.assertEqual(self.app._textCursor.text, self.scenario.INNER[0])
        # Percorre os restantes parágrafos internos.
        self.app.script_timelineNext(self.gesture)
        self.assertEqual(self.last_speech(), self.scenario.INNER[1])
        self.app.script_timelineNext(self.gesture)
        self.assertEqual(self.last_speech(), self.scenario.INNER[2])
        # Transição natural para o texto seguinte.
        self.app.script_timelineNext(self.gesture)
        self.assertEqual(self.last_speech(), self.scenario.AFTER[0])
        self.app.script_timelineNext(self.gesture)
        self.assertEqual(self.last_speech(), self.scenario.AFTER[1])
        self.app.script_timelineNext(self.gesture)
        self.assertEqual(self.last_speech(), self.scenario.AFTER[2])
        # Voltar até ao botão permite recolher com Espaço.
        for _ in range(6):
            self.app.script_timelinePrevious(self.gesture)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.reason)
        self.assertEqual(self.last_message(), "Raciocínio, 16 segundos, botão, expandido")
        self.app.script_timelineSpace(self.gesture)
        self.assertEqual(pattern.collapse_calls, 1)
        self.assertEqual(self.scenario.reason.state, 0)
        self.assertEqual(self.last_message(), "Raciocínio, 16 segundos, botão, recolhido")
        self.assertEqual(FOCUSED, [])
        self.assertEqual(SENT, [])
        # Depois de recolher, baixo lê o texto seguinte sem saltos.
        self.app.script_timelineNext(self.gesture)
        self.assertIsNone(self.app._inlineCurrent)
        self.assertEqual(self.last_speech(), self.scenario.AFTER[0])

    def test_up_from_following_text_enters_button_and_expanded_content_in_reverse(self):
        self.scenario.reason.set_state(1)
        self.start()
        self.assertEqual(self.last_speech(), self.scenario.LINE_PREFIX)
        self.app.script_timelineNext(self.gesture)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.reason)
        self.assertEqual(self.last_message(), "Raciocínio, 16 segundos, botão, expandido")
        self.app.script_timelineNext(self.gesture)
        self.assertEqual(self.last_speech(), self.scenario.INNER[0])
        # Descer até à primeira linha AFTER e subir de novo pelo conteúdo interno.
        for _ in range(3):
            self.app.script_timelineNext(self.gesture)
        self.assertEqual(self.last_speech(), self.scenario.AFTER[0])
        self.app.script_timelinePrevious(self.gesture)
        self.assertEqual(self.last_speech(), self.scenario.INNER[2])
        self.app.script_timelinePrevious(self.gesture)
        self.assertEqual(self.last_speech(), self.scenario.INNER[1])
        self.app.script_timelinePrevious(self.gesture)
        self.assertEqual(self.last_speech(), self.scenario.INNER[0])
        self.app.script_timelinePrevious(self.gesture)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.reason)
        self.assertEqual(self.last_message(), "Raciocínio, 16 segundos, botão, expandido")
        self.app.script_timelinePrevious(self.gesture)
        self.assertIsNone(self.app._inlineCurrent)
        self.assertEqual(self.last_speech(), self.scenario.LINE_PREFIX)

    def test_trailing_button_boundary_and_new_content(self):
        self.start()
        self.app.script_timelineNext(self.gesture)  # reasoning
        self.app.script_timelineNext(self.gesture)  # AFTER[0]
        self.app.script_timelineNext(self.gesture)  # AFTER[1]
        self.app.script_timelineNext(self.gesture)  # AFTER[2]
        self.app.script_timelineNext(self.gesture)  # trailing button
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.end)
        self.assertEqual(self.last_message(), "Executou 5 comandos, botão, recolhido")
        counts_before = (self.scenario.reason.pattern.expand_calls, self.scenario.end.pattern.expand_calls)
        self.app.script_timelineNext(self.gesture)
        self.assertEqual(self.last_message(), "Fim da cronologia.")
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.end)
        self.assertEqual(counts_before, (self.scenario.reason.pattern.expand_calls, self.scenario.end.pattern.expand_calls))
        # Novo conteúdo textual após o botão: próxima seta para baixo lê-o.
        self.scenario.add_line("Mensagem nova depois do botão.")
        self.app.script_timelineNext(self.gesture)
        self.assertIsNone(self.app._inlineCurrent)
        self.assertEqual(self.last_speech(), "Mensagem nova depois do botão.")
        self.assertEqual(self.app._textCursor.text, "Mensagem nova depois do botão.")
        # O botão final continua alcançável ao subir.
        self.app.script_timelinePrevious(self.gesture)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.end)

    def test_buttons_at_start_of_timeline_and_start_boundary(self):
        reset_stubs()
        self.scenario = RichScenario(start_buttons=[
            ("Compactada", "divider"),
            ("Executou 2 comandos", "trigger"),
        ])
        self.app = FakeApp()
        self.app._timeline_override = self.scenario.timeline
        self.gesture = make_gesture()
        self.start()
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.start_buttons[0])
        self.assertEqual(self.last_message(), "Compactada, botão, recolhido")
        self.app.script_timelinePrevious(self.gesture)
        self.assertEqual(self.last_message(), "Início da cronologia.")
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.start_buttons[0])
        self.app.script_timelineNext(self.gesture)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.start_buttons[1])
        self.assertEqual(self.last_message(), "Executou 2 comandos, botão, recolhido")
        self.app.script_timelineNext(self.gesture)
        self.assertIsNone(self.app._inlineCurrent)
        self.assertEqual(self.last_speech(), self.scenario.LINE_PREFIX)
        self.app.script_timelinePrevious(self.gesture)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.start_buttons[1])
        self.app.script_timelinePrevious(self.gesture)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.start_buttons[0])

    def test_space_on_plain_text_and_enter_on_button(self):
        self.start()
        before_messages = list(MESSAGES)
        before_speech = list(SPEECH)
        self.app.script_timelineSpace(self.gesture)
        self.assertEqual(MESSAGES, before_messages)
        self.assertEqual(SPEECH, before_speech)
        self.assertEqual(SENT, [])
        self.assertEqual(self.scenario.reason.pattern.expand_calls, 0)
        # Enter sobre o botão usa o mesmo padrão, sem foco real.
        self.app.script_timelineNext(self.gesture)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.reason)
        self.app.script_readFull(self.gesture)
        self.assertEqual(self.scenario.reason.pattern.expand_calls, 1)
        self.assertEqual(self.scenario.reason.state, 1)
        self.assertEqual(self.last_message(), "Raciocínio, 16 segundos, botão, expandido")
        self.assertEqual(FOCUSED, [])
        self.assertEqual(SENT, [])

    def test_copy_item_on_button_uses_localized_label(self):
        self.start()
        self.app.script_timelineNext(self.gesture)
        self.app.script_copyItem(self.gesture)
        self.assertEqual(COPIED, ["Raciocínio, 16 segundos"])
        self.assertIn("Copiado: botão atual", MESSAGES[-1])

    def test_toggle_failure_and_unsupported_leaf(self):
        self.start()
        self.app.script_timelineNext(self.gesture)
        self.scenario.reason.fail_expand = True
        self.app.script_timelineSpace(self.gesture)
        self.assertEqual(self.last_message(), "Não foi possível expandir ou recolher este botão.")
        self.assertEqual(self.scenario.reason.state, 0)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.reason)
        self.scenario.reason.fail_expand = False
        self.scenario.reason.state = 3  # LeafNode
        self.app.script_timelineSpace(self.gesture)
        self.assertEqual(self.last_message(), "Este botão não pode ser expandido nem recolhido.")
        self.assertEqual(self.scenario.reason.pattern.expand_calls, 1)
        self.app.script_timelinePrevious(self.gesture)
        self.app.script_timelineNext(self.gesture)
        self.assertEqual(self.last_message(), "Raciocínio, 16 segundos, botão, não expansível")

    def test_buttons_without_expand_collapse_pattern_are_ignored(self):
        self.scenario.reason.has_pattern = False
        self.scenario.reason.pattern = None
        self.start()
        self.app.script_timelineNext(self.gesture)
        self.assertIsNone(self.app._inlineCurrent)
        self.assertEqual(self.last_speech(), self.scenario.AFTER[0])

    def test_raw_range_geometry_fallback(self):
        self.scenario.doc.raw_only = True
        self.start()
        self.app.script_timelineNext(self.gesture)
        self.assertIs(self.app._inlineCurrent["obj"], self.scenario.reason)
        self.assertEqual(self.last_message(), "Raciocínio, 16 segundos, botão, recolhido")

    def test_flat_geometry_with_inline_button_mid_visual_row(self):
        doc = FakeRichDoc()
        doc.lines = ["Antes e depois na mesma linha.", "Linha seguinte."]
        doc.rects = [
            [(452, 100, 70, 30), (650, 100, 70, 30)],
            [(452, 140, 400, 30)],
        ]
        counter = ScanCounter()
        timeline = FakeRichTimeline(doc, counter)
        mid = FakeButtonNode("Detalhes", aid="trigger", state=0, location=(540, 100, 90, 30))
        timeline._groups = [FakeGroupNode("th-msg_row", [mid], counter)]
        app = FakeApp()
        app._timeline_override = timeline
        app.script_timelineStart(make_gesture())
        self.assertEqual(SPEECH[-1][0].text, doc.lines[0])
        app.script_timelineNext(make_gesture())
        self.assertIs(app._inlineCurrent["obj"], mid)
        self.assertEqual(MESSAGES[-1], "Detalhes, botão, recolhido")
        app.script_timelineNext(make_gesture())
        self.assertIsNone(app._inlineCurrent)
        self.assertEqual(SPEECH[-1][0].text, doc.lines[1])
        app.script_timelinePrevious(make_gesture())
        self.assertIs(app._inlineCurrent["obj"], mid)
        app.script_timelinePrevious(make_gesture())
        self.assertIsNone(app._inlineCurrent)
        self.assertEqual(SPEECH[-1][0].text, doc.lines[0])

    def test_home_and_end_preserve_inline_behavior(self):
        self.start()
        self.app.script_timelineNext(self.gesture)
        self.app.script_timelineNext(self.gesture)
        self.assertEqual(self.last_speech(), self.scenario.AFTER[0])
        self.app.script_lastItem(self.gesture)
        self.assertEqual(self.last_speech(), self.scenario.AFTER[2])
        self.assertIsNone(self.app._inlineCurrent)
        self.app.script_firstItem(self.gesture)
        self.assertEqual(self.last_speech(), self.scenario.LINE_PREFIX)
        self.assertIsNone(self.app._inlineCurrent)


class InlineButtonPerformanceAndIsolationTests(unittest.TestCase):
    def setUp(self):
        reset_stubs()
        self.scenario = RichScenario()
        self.app = FakeApp()
        self.app._timeline_override = self.scenario.timeline
        self.gesture = make_gesture()

    def test_no_tree_search_per_keypress_and_bounded_discovery(self):
        self.app.script_timelineStart(self.gesture)
        scans_after_entry = self.app._inlineScans
        reads_after_entry = self.scenario.counter.node_reads
        self.assertGreaterEqual(scans_after_entry, 1)
        # A descoberta inicial é limitada e visita poucos nós nesta árvore.
        self.assertLessEqual(reads_after_entry, MODULE.AppModule.INLINE_MAX_NODES)
        # Percorrer texto, botão, texto interno e voltar não volta a ler filhos.
        self.app.script_timelineNext(self.gesture)  # botão
        self.app.script_timelineSpace(self.gesture)  # expande (1 nova descoberta)
        reads_after_toggle = self.scenario.counter.node_reads
        scans_after_toggle = self.app._inlineScans
        for _ in range(12):
            self.app.script_timelineNext(self.gesture)
        for _ in range(12):
            self.app.script_timelinePrevious(self.gesture)
        self.assertEqual(self.app._inlineScans, scans_after_toggle)
        self.assertEqual(self.scenario.counter.node_reads, reads_after_toggle)
        self.assertLessEqual(scans_after_toggle, scans_after_entry + 1)

    def test_prompt_box_arrows_space_and_shift_tab_are_not_interfered(self):
        prompt = types.SimpleNamespace(
            role=MODULE.controlTypes.Role.EDITABLETEXT,
            UIAAutomationId="q-input",
            parent=None,
        )
        MODULE.api.getFocusObject = lambda: prompt
        reads_before = self.scenario.counter.node_reads
        scans_before = self.app._inlineScans
        self.assertFalse(self.app._navigationActive)
        sent = []
        gesture = make_gesture(sent)
        self.app.script_timelineNext(gesture)
        self.app.script_timelinePrevious(gesture)
        self.app.script_timelineSpace(gesture)
        self.assertEqual(sent, ["sent", "sent", "sent"])
        self.assertEqual(SPEECH, [])
        self.assertEqual(self.scenario.counter.node_reads, reads_before)
        self.assertEqual(self.app._inlineScans, scans_before)
        gestures = getattr(MODULE.AppModule, "_AppModule__gestures")
        self.assertFalse(any("tab" in key.lower() for key in gestures))
        self.assertEqual(CALLBACKS and CALLBACKS[-1][0], 120)

    def test_geometry_without_buttons_keeps_native_text_navigation(self):
        self.scenario.with_end = False
        self.scenario.reason.has_pattern = False
        self.scenario.reason.pattern = None
        self.app.script_timelineStart(self.gesture)
        self.app.script_timelineNext(self.gesture)
        self.assertEqual(SPEECH[-1][0].text, self.scenario.AFTER[0])
        self.app.script_timelinePrevious(self.gesture)
        self.assertEqual(SPEECH[-1][0].text, self.scenario.LINE_PREFIX)
        self.assertIsNone(self.app._inlineCurrent)


class InlineButtonLocalizationTests(unittest.TestCase):
    def setUp(self):
        reset_stubs()
        self.scenario = RichScenario()
        self.app = FakeApp()
        self.app._timeline_override = self.scenario.timeline
        self.gesture = make_gesture()
        self.old_language_handler = sys.modules.get("languageHandler")
        language_handler = types.ModuleType("languageHandler")
        self.language = "pt_PT"
        language_handler.getLanguage = lambda: self.language
        sys.modules["languageHandler"] = language_handler

    def tearDown(self):
        if self.old_language_handler is None:
            sys.modules.pop("languageHandler", None)
        else:
            sys.modules["languageHandler"] = self.old_language_handler

    def test_all_languages_have_the_same_new_keys_and_no_empty_texts(self):
        tables = MODULE.LANGUAGE_STRINGS
        self.assertEqual(set(tables), {"pt_PT", "en", "es"})
        reference = set(tables["pt_PT"])
        for language in ("en", "es"):
            self.assertEqual(set(tables[language]), reference, language)
        for language, table in tables.items():
            for key, value in table.items():
                self.assertTrue(str(value).strip(), (language, key))
                self.assertNotIn("\ufffd", str(value), (language, key))

    def test_button_announcements_in_pt_en_es(self):
        expected = {
            "pt_PT": "Raciocínio, 16 segundos, botão, recolhido",
            "en_US": "Reasoning, 16 seconds, button, collapsed",
            "es_ES": "Razonamiento, 16 segundos, botón, contraído",
        }
        expected_expanded = {
            "pt_PT": "expandido",
            "en_US": "expanded",
            "es_ES": "expandido",
        }
        for language, text in expected.items():
            self.language = language
            MODULE.api.getFocusObject = lambda: None
            app = FakeApp()
            app._timeline_override = self.scenario.timeline
            app.script_timelineStart(make_gesture())
            app.script_timelineNext(make_gesture())
            self.assertEqual(MESSAGES[-1], text, language)
            app.script_timelineSpace(make_gesture())
            self.assertIn(expected_expanded[language], MESSAGES[-1].lower(), language)
            # Repor o botão para o idioma seguinte.
            self.scenario.reason.set_state(0)

    def test_one_second_and_unnamed_button_in_three_languages(self):
        for language, one_second, unnamed in [
            ("pt_PT", "Raciocínio, 1 segundo", "botão sem nome"),
            ("en_US", "Reasoning, 1 second", "unnamed button"),
            ("es_ES", "Razonamiento, 1 segundo", "botón sin nombre"),
        ]:
            self.language = language
            button = {"obj": None, "aid": "trigger", "name": "Raciocínio 1s", "rect": None}
            self.assertEqual(MODULE.AppModule._button_display_name(self._app(), button), one_second)
            button["name"] = ""
            self.assertEqual(MODULE.AppModule._button_display_name(self._app(), button), unnamed)

    def _app(self):
        return FakeApp()


if __name__ == "__main__":
    unittest.main(verbosity=2)
