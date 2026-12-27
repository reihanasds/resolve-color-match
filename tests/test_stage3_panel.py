"""End-to-end automated tests for Stage 3 Native Resolve UIManager Panel."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "resolve_scripts"))
sys.path.insert(0, str(PROJECT_ROOT / "tests"))

from ColorMatch_Panel import build_and_run_panel
from color_match_core import load_config
from test_stage2 import FakeResolve, SAMPLES_DIR


class FakeWidget:
    def __init__(self, widget_type: str, props: dict | None = None, children: list | None = None):
        props = props or {}
        self.widget_type = widget_type
        self.ID = props.get("ID")
        self.Text = props.get("Text", "")
        self.PlaceholderText = props.get("PlaceholderText", "")
        self.Checked = bool(props.get("Checked", False))
        self.Minimum = 0
        self.Maximum = 100
        self.Value = 0
        self.children = children or []
        self._items: list[str] = []
        self._current_index = 0

    def AddItem(self, text: str) -> None:
        self._items.append(str(text))

    @property
    def CurrentIndex(self) -> int:
        return self._current_index

    @CurrentIndex.setter
    def CurrentIndex(self, idx: int) -> None:
        self._current_index = int(idx)

    @property
    def CurrentText(self) -> str:
        if 0 <= self._current_index < len(self._items):
            return self._items[self._current_index]
        return ""


class FakeEventNode:
    def __getattr__(self, name: str):
        node = FakeEventNode()
        setattr(self, name, node)
        return node


class FakeWindow:
    def __init__(self, props: dict, children: list):
        self.ID = props.get("ID")
        self.props = props
        self.children = children
        self.On = FakeEventNode()
        self.shown = False
        self.hidden = False
        self._registry: dict[str, FakeWidget] = {}
        self._collect(children)

    def _collect(self, nodes: list) -> None:
        for n in nodes:
            if isinstance(n, FakeWidget):
                if n.ID:
                    self._registry[n.ID] = n
                self._collect(n.children)

    def GetItems(self) -> dict[str, FakeWidget]:
        return self._registry

    def Show(self) -> None:
        self.shown = True

    def Hide(self) -> None:
        self.hidden = True


class FakeUIManager:
    def __getattr__(self, widget_type: str):
        def _builder(props: dict | None = None, children: list | None = None):
            return FakeWidget(widget_type, props, children)

        return _builder


class FakeDispatcher:
    def __init__(self, ui: FakeUIManager):
        self.ui = ui
        self.loop_ran = False
        self.loop_exited = False
        self.last_window: FakeWindow | None = None

    def AddWindow(self, props: dict, children: list) -> FakeWindow:
        self.last_window = FakeWindow(props, children)
        return self.last_window

    def RunLoop(self) -> None:
        self.loop_ran = True

    def ExitLoop(self) -> None:
        self.loop_exited = True


class FakeBMD:
    @staticmethod
    def UIDispatcher(ui: FakeUIManager) -> FakeDispatcher:
        return FakeDispatcher(ui)


class FakeFusion:
    def __init__(self, chosen_ref: Path):
        self.UIManager = FakeUIManager()
        self.chosen_ref = chosen_ref

    def RequestFile(self, start_dir: str, default_file: str, opts: dict) -> str:
        return str(self.chosen_ref)


class TestStage3Panel(unittest.TestCase):
    def test_panel_build_create_grade_live_cdl_and_bypass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            mock_lut_dir = tmp_dir / "MasterLUT"
            fake_drx = tmp_dir / "6node_skin_layer_mixer.drx"
            fake_drx.write_text("<drx-placeholder/>", encoding="utf-8")

            resolve = FakeResolve(SAMPLES_DIR / "src-cinema-portrait.jpg")
            fusion = FakeFusion(SAMPLES_DIR / "ref-acam-bridge.jpg")
            cfg = load_config()
            cfg["master_lut_dir"] = str(mock_lut_dir)
            cfg["drx_template"] = str(fake_drx)

            ctx = build_and_run_panel(
                resolve=resolve,
                fusion=fusion,
                bmd_mod=FakeBMD,
                config=cfg,
                auto_run_loop=False,
            )
            itm = ctx["items"]
            win = ctx["window"]
            disp = ctx["dispatcher"]

            # 1. Verify initial UI population
            self.assertIn("A001_C014_SLOG3.mov", itm["ClipInfoLabel"].Text)
            self.assertEqual(itm["IdtCombo"].CurrentText, "srgb")
            self.assertEqual(itm["SizeCombo"].CurrentText, "33")

            # 2. Browse Reference Still via RequestFile
            win.On.BrowseRefBtn.Clicked({})
            self.assertEqual(itm["RefPathEdit"].Text, str(SAMPLES_DIR / "ref-acam-bridge.jpg"))

            # 3. Adjust sliders
            itm["MasterSlider"].Value = 80
            win.On.MasterSlider.ValueChanged({"Value": 80})
            self.assertEqual(itm["MasterVal"].Text, "80%")

            itm["SkinSlider"].Value = 90
            win.On.SkinSlider.ValueChanged({"Value": 90})
            self.assertEqual(itm["SkinVal"].Text, "90%")

            # 4. Click Create Grade (runs real .venv engine.node_decomposer!)
            win.On.CreateGradeBtn.Clicked({})
            self.assertIn("[OK] Grade 6-Node selesai", itm["StatusLog"].Text)
            self.assertIn("direct_reference_skin", itm["StatusLog"].Text)
            self.assertIn(3, resolve.item.luts)
            self.assertIn(4, resolve.item.luts)
            self.assertIn(5, resolve.item.luts)

            base_slope_r = float(resolve.item.cdls["2"]["Slope"].split()[0])

            # 5. Live Real-Time Exposure & Saturation Trim on Node 2 CDL (instant, no subprocess!)
            win.On.ExpTrimSlider.ValueChanged({"Value": 50})  # +0.50 stops
            self.assertEqual(itm["ExpTrimVal"].Text, "+0.50")
            boosted_slope_r = float(resolve.item.cdls["2"]["Slope"].split()[0])
            self.assertGreater(boosted_slope_r, base_slope_r)

            win.On.SatTrimSlider.ValueChanged({"Value": 125})  # 1.25 sat
            self.assertEqual(itm["SatTrimVal"].Text, "1.25")
            self.assertEqual(resolve.item.cdls["2"]["Saturation"], "1.2500")

            # 6. Reset Trim restores base CDL
            win.On.ResetTrimBtn.Clicked({})
            self.assertEqual(itm["ExpTrimVal"].Text, "+0.00")
            self.assertAlmostEqual(
                float(resolve.item.cdls["2"]["Slope"].split()[0]),
                base_slope_r,
                places=3,
            )

            # 7. Bypass Skin & Bypass Match toggles
            win.On.ToggleSkinBtn.Clicked({})
            self.assertFalse(resolve.item.graph.enabled[5])
            self.assertEqual(itm["ToggleSkinBtn"].Text, "Enable Skin")

            win.On.ToggleAllBtn.Clicked({})
            self.assertTrue(all(resolve.item.graph.enabled[i] is False for i in (2, 3, 4, 5)))
            self.assertEqual(itm["ToggleAllBtn"].Text, "Enable Match")

            # 8. Close window exits dispatcher loop cleanly
            win.On.ColorMatchWin.Close({})
            self.assertTrue(disp.loop_exited)


if __name__ == "__main__":
    unittest.main(verbosity=2)
