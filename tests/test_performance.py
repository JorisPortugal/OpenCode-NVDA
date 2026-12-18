# -*- coding: utf-8 -*-
"""Comparação de desempenho entre a versão 2.2.0 e a referência 2.1.1.

Mede o custo por tecla da navegação TextInfo com botões intercalados (2.2.0)
contra a navegação TextInfo simples da versão instalada anterior (2.1.1) e
confirma que a descoberta de botões não é repetida a cada tecla.

Correr com:  python -X utf8 tests/test_performance.py
"""

import importlib.util
import sys
import time
import types
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

import test_inline_buttons as inline  # noqa: E402

MODULE = inline.MODULE
REFERENCE_SOURCE = TESTS_DIR.parent / "backup" / "reference-2.1.1" / "opencode-desktop.py"


def load_reference():
    spec = importlib.util.spec_from_file_location("opencode_nvda_ref_211", REFERENCE_SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REFERENCE = load_reference()


class ReferenceApp(REFERENCE.AppModule):
    def __init__(self):
        self.api = REFERENCE.OpenCodeAPI()
        self._init_state()
        self.rootNVDAObject = None
        self._timeline_override = None

    def _session_from_uia(self):
        return "ses_teste"

    def _app_is_foreground(self):
        return True

    def _locateTimeline(self):
        return self._timeline_override


def cycle_new(app, gesture, downs=6, ups=6):
    for _ in range(downs):
        app.script_timelineNext(gesture)
    for _ in range(ups):
        app.script_timelinePrevious(gesture)


def cycle_reference(app, gesture, downs=6, ups=6):
    for _ in range(downs):
        app.script_timelineNext(gesture)
    for _ in range(ups):
        app.script_timelinePrevious(gesture)


def benchmark(callback, cycles, warmup=3):
    for _ in range(warmup):
        callback()
    started = time.perf_counter()
    for _ in range(cycles):
        callback()
    return time.perf_counter() - started


class PerformanceComparisonTests(unittest.TestCase):
    CYCLES = 80
    KEYS_PER_CYCLE = 12

    def setUp(self):
        inline.reset_stubs()

    def test_cached_navigation_is_fast_and_does_no_tree_search_per_key(self):
        scenario = inline.RichScenario()
        app = inline.FakeApp()
        app._timeline_override = scenario.timeline
        gesture = inline.make_gesture()
        app.script_timelineStart(gesture)
        scans_after_entry = app._inlineScans
        reads_after_entry = scenario.counter.node_reads
        self.assertGreaterEqual(scans_after_entry, 1)
        self.assertLessEqual(reads_after_entry, MODULE.AppModule.INLINE_MAX_NODES)

        # Aquecimento: a primeira volta pode atualizar a cache ao expandir ou
        # passar por um botão; depois disso o estado é estável.
        cycle_new(app, gesture)
        scans_before = app._inlineScans
        reads_before = scenario.counter.node_reads
        callbacks_before = len(inline.CALLBACKS)

        elapsed_new = benchmark(lambda: cycle_new(app, gesture), self.CYCLES, warmup=0)
        total_keys = self.CYCLES * self.KEYS_PER_CYCLE
        self.assertEqual(app._inlineScans, scans_before)
        self.assertEqual(scenario.counter.node_reads, reads_before)
        self.assertEqual(len(inline.CALLBACKS), callbacks_before)
        self.assertLessEqual(scans_before, scans_after_entry + 1)
        self.assertLess(elapsed_new / total_keys, 0.001,
                        "Navegação 2.2.0 demasiado lenta por tecla: %.6f s" % (elapsed_new / total_keys))
        print("\n2.2.0: %.3f ms para %d teclas (%.4f ms/tecla), scans=%d, leituras de nós=%d"
              % (elapsed_new * 1000, total_keys, elapsed_new * 1000 / total_keys,
                 app._inlineScans, scenario.counter.node_reads))

    def test_compare_with_reference_2_1_1_and_naive_rescan(self):
        # 2.2.0 com botões intercalados (cache ativa).
        scenario = inline.RichScenario()
        app = inline.FakeApp()
        app._timeline_override = scenario.timeline
        gesture = inline.make_gesture()
        app.script_timelineStart(gesture)
        cycle_new(app, gesture)  # aquecimento/cache
        elapsed_new = benchmark(lambda: cycle_new(app, gesture), self.CYCLES, warmup=0)
        keys = self.CYCLES * self.KEYS_PER_CYCLE
        per_key_new = elapsed_new / keys
        new_reads = scenario.counter.node_reads

        # 2.1.1: navegação TextInfo sem botões intercalados.
        inline.reset_stubs()
        ref_scenario = inline.RichScenario()
        ref_app = ReferenceApp()
        ref_app._timeline_override = ref_scenario.timeline
        ref_gesture = inline.make_gesture()
        ref_app.script_timelineStart(ref_gesture)
        cycle_reference(ref_app, ref_gesture)
        elapsed_ref = benchmark(lambda: cycle_reference(ref_app, ref_gesture), self.CYCLES, warmup=0)
        per_key_ref = elapsed_ref / keys
        ref_reads = ref_scenario.counter.node_reads

        # Estratégia ingénua: voltar a descobrir a árvore a cada tecla.
        inline.reset_stubs()
        naive_scenario = inline.RichScenario()
        naive_app = inline.FakeApp()
        naive_app._timeline_override = naive_scenario.timeline
        naive_gesture = inline.make_gesture()
        naive_app.script_timelineStart(naive_gesture)

        def naive_cycle():
            for _ in range(6):
                naive_app._ensure_inline_buttons(refresh=True)
                naive_app.script_timelineNext(naive_gesture)
            for _ in range(6):
                naive_app._ensure_inline_buttons(refresh=True)
                naive_app.script_timelinePrevious(naive_gesture)

        elapsed_naive = benchmark(naive_cycle, self.CYCLES, warmup=0)
        per_key_naive = elapsed_naive / keys
        naive_reads = naive_scenario.counter.node_reads

        # Diferenças de leitura da árvore são determinísticas. O tempo é apenas
        # comparado com margens largas para não tornar o teste instável.
        self.assertEqual(new_reads, scenario.counter.node_reads)
        self.assertLessEqual(new_reads, MODULE.AppModule.INLINE_MAX_NODES + 60 * 6)
        self.assertGreater(naive_reads, new_reads * 10)
        self.assertLess(per_key_new, 0.001)
        self.assertLess(per_key_new, per_key_ref * 12 + 0.0005)
        self.assertLess(per_key_new, per_key_naive)
        print(
            "\nComparação (%d teclas):\n"
            "  2.1.1 referência (só texto): %.3f ms total, %.4f ms/tecla, leituras de filhos=%d\n"
            "  2.2.0 com botões em cache:   %.3f ms total, %.4f ms/tecla, leituras de filhos=%d\n"
            "  2.2.0 redescoberta por tecla:%.3f ms total, %.4f ms/tecla, leituras de filhos=%d\n"
            "  fator 2.2.0/2.1.1: %.2fx; ganho sobre redescoberta por tecla: %.1fx"
            % (
                keys,
                elapsed_ref * 1000, per_key_ref * 1000, ref_reads,
                elapsed_new * 1000, per_key_new * 1000, new_reads,
                elapsed_naive * 1000, per_key_naive * 1000, naive_reads,
                per_key_new / per_key_ref if per_key_ref else 0.0,
                per_key_naive / per_key_new if per_key_new else 0.0,
            )
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
