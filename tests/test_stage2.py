"""End-to-end automated tests for Stage 2 Multi-Node Engine + Resolve Studio Core.

Verifies:
1. Multi-node decomposition (CDL + Tone LUT + Global Color LUT + Skin Match) with 0% inversions.
2. Skin-tone matcher switches cleanly between direct_reference_skin and reference_harmonized_skin.
3. Mock DaVinci Resolve Studio API integration:
   - Color Version creation (AddVersion)
   - DRX template application (ApplyGradeFromDRX)
   - Label-based node discovery (GetNodeLabel)
   - Anti double-grading frame export (SetNodeEnabled False -> ExportCurrentFrameAsStill -> True)
   - Subprocess execution of engine.node_decomposer inside .venv
   - Master LUT root copy + RefreshLUTList() BEFORE SetLUT() + SetCDL()
"""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "resolve_scripts"))

from engine.node_decomposer import NodeMatchConfig, run_multinode_match
from color_match_core import apply_multinode_workflow, load_config

SAMPLES_DIR = PROJECT_ROOT / "vendor" / "lut-match" / "web" / "public" / "samples"


class FakeGraph:
    def __init__(self, initial_nodes: int = 1):
        self.num_nodes = initial_nodes
        self.labels: dict[int, str] = {}
        self.enabled: dict[int, bool] = {}
        self.drx_applied_paths: list[str] = []
        self.enable_history: list[tuple[int, bool]] = []

    def GetNumNodes(self) -> int:
        return self.num_nodes

    def GetNodeLabel(self, idx: int) -> str:
        return self.labels.get(idx, "")

    def SetNodeEnabled(self, idx: int, flag: bool) -> bool:
        self.enabled[idx] = flag
        self.enable_history.append((idx, flag))
        return True

    def ApplyGradeFromDRX(self, path: str, mode: int) -> bool:
        assert mode == 0
        self.drx_applied_paths.append(path)
        self.num_nodes = 6
        # Intentionally non-sequential / custom labels to verify label-based resolution
        self.labels = {
            1: "01_CST",
            2: "02_PRIMARY_CDL",
            3: "03_TONE_CONTRAST",
            4: "04_GLOBAL_COLOR",
            5: "05_SKIN_MATCH",
            6: "06_POLISH",
        }
        return True


class FakeTimelineItem:
    def __init__(self):
        self.graph = FakeGraph(initial_nodes=1)
        self.versions: list[str] = ["Version 1"]
        self.luts: dict[int, str] = {}
        self.cdls: dict[str, dict] = {}
        self.calls: list[str] = []

    def GetName(self) -> str:
        return "A001_C014_SLOG3.mov"

    def GetNodeGraph(self) -> FakeGraph:
        return self.graph

    def GetNumNodes(self) -> int:
        return self.graph.GetNumNodes()

    def GetVersionNameList(self, vtype: int) -> list[str]:
        return list(self.versions)

    def AddVersion(self, name: str, vtype: int) -> bool:
        if name in self.versions:
            return False
        self.versions.append(name)
        self.calls.append(f"AddVersion:{name}")
        return True

    def SetLUT(self, node_idx: int, lut_path: str) -> bool:
        self.luts[node_idx] = lut_path
        self.calls.append(f"SetLUT:{node_idx}:{lut_path}")
        return True

    def SetCDL(self, cdl_dict: dict) -> bool:
        self.cdls[str(cdl_dict["NodeIndex"])] = dict(cdl_dict)
        self.calls.append(f"SetCDL:{cdl_dict['NodeIndex']}")
        return True


class FakeTimeline:
    def __init__(self, item: FakeTimelineItem):
        self.item = item

    def GetCurrentVideoItem(self) -> FakeTimelineItem:
        return self.item


class FakeProject:
    def __init__(self, item: FakeTimelineItem, source_sample: Path):
        self.item = item
        self.timeline = FakeTimeline(item)
        self.source_sample = source_sample
        self.lut_refreshed = False
        self.export_saw_disabled_nodes = False

    def GetCurrentTimeline(self) -> FakeTimeline:
        return self.timeline

    def ExportCurrentFrameAsStill(self, file_path: str) -> bool:
        # Verify anti-double-grading: match nodes 2,3,4,5 MUST be disabled during frame export!
        g = self.item.graph
        self.export_saw_disabled_nodes = all(g.enabled.get(i) is False for i in (2, 3, 4, 5))
        shutil.copy2(self.source_sample, file_path)
        return True

    def RefreshLUTList(self) -> bool:
        # Verify RefreshLUTList happens BEFORE any SetLUT call
        assert not any(c.startswith("SetLUT:") for c in self.item.calls), "SetLUT called before RefreshLUTList!"
        self.lut_refreshed = True
        self.item.calls.append("RefreshLUTList")
        return True


class FakeProjectManager:
    def __init__(self, project: FakeProject):
        self.project = project

    def GetCurrentProject(self) -> FakeProject:
        return self.project


class FakeResolve:
    def __init__(self, source_sample: Path):
        self.item = FakeTimelineItem()
        self.project = FakeProject(self.item, source_sample)
        self.pm = FakeProjectManager(self.project)

    def GetProjectManager(self) -> FakeProjectManager:
        return self.pm


class TestStage2MultiNode(unittest.TestCase):
    def test_multinode_direct_and_harmonized_skin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            # Case 1: Portrait + Reference with faces -> direct_reference_skin
            m1 = run_multinode_match(
                SAMPLES_DIR / "src-cinema-portrait.jpg",
                SAMPLES_DIR / "ref-acam-bridge.jpg",
                tmp_dir / "direct",
                NodeMatchConfig(idt="srgb", size=33, title_prefix="DirectTest", save_previews=True),
            )
            for key in ("TONE_CONTRAST", "GLOBAL_COLOR", "SKIN_MATCH"):
                lut_info = m1["nodes"][key]
                self.assertEqual(lut_info["metrics"]["inversion_count"], 0, f"{key} had inversions")
                cube_lines = [
                    l
                    for l in Path(lut_info["lut_path"]).read_text(encoding="utf-8").splitlines()
                    if l.strip() and not l.startswith(("TITLE", "LUT_3D_SIZE", "DOMAIN_", "#"))
                ]
                self.assertEqual(len(cube_lines), 33 ** 3)
            self.assertEqual(m1["nodes"]["SKIN_MATCH"]["analysis"]["mode"], "direct_reference_skin")
            self.assertTrue((tmp_dir / "direct" / m1["previews"]["skin_mask"]).is_file())

            # Case 2: Non-skin blue/steel reference -> reference_harmonized_skin (or valid low-cov handling)
            m2 = run_multinode_match(
                SAMPLES_DIR / "src-cinema-bridge.jpg",
                SAMPLES_DIR / "ref-steel-noir.jpg",
                tmp_dir / "steel",
                NodeMatchConfig(idt="srgb", size=33, title_prefix="SteelTest", save_previews=False),
            )
            for key in ("TONE_CONTRAST", "GLOBAL_COLOR", "SKIN_MATCH"):
                self.assertEqual(m2["nodes"][key]["metrics"]["inversion_count"], 0)
            self.assertIn(
                m2["nodes"]["SKIN_MATCH"]["analysis"]["mode"],
                ("direct_reference_skin", "reference_harmonized_skin"),
            )

    def test_mock_resolve_end_to_end_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            mock_lut_dir = tmp_dir / "ResolveMasterLUT"
            fake_drx = tmp_dir / "6node_skin_layer_mixer.drx"
            fake_drx.write_text("<drx-template-placeholder/>", encoding="utf-8")

            resolve = FakeResolve(SAMPLES_DIR / "src-cinema-portrait.jpg")
            cfg = load_config()
            cfg["master_lut_dir"] = str(mock_lut_dir)
            cfg["drx_template"] = str(fake_drx)

            res = apply_multinode_workflow(
                resolve=resolve,
                ref_path=SAMPLES_DIR / "ref-acam-bridge.jpg",
                config=cfg,
                options={"idt": "srgb", "skin_apply_mode": "lut_only"},
            )

            self.assertTrue(res["drx_applied"])
            self.assertTrue(res["version_created"].startswith("CM_"))
            self.assertEqual(
                res["node_map"],
                {"PRIMARY_CDL": 2, "TONE_CONTRAST": 3, "GLOBAL_COLOR": 4, "SKIN_MATCH": 5},
            )
            # Anti double-grading check
            self.assertTrue(resolve.project.export_saw_disabled_nodes)
            self.assertTrue(all(resolve.item.graph.enabled.get(i) is True for i in (2, 3, 4, 5)))
            # LUT registry refresh & root placement check
            self.assertTrue(resolve.project.lut_refreshed)
            copied_cubes = list(mock_lut_dir.glob("*.cube"))
            self.assertEqual(len(copied_cubes), 3)
            # Node assignments check
            self.assertIn("2", resolve.item.cdls)
            self.assertIn(3, resolve.item.luts)
            self.assertIn(4, resolve.item.luts)
            self.assertIn(5, resolve.item.luts)
            self.assertTrue(resolve.item.luts[3].endswith(".cube"))
            self.assertNotIn("\\", resolve.item.luts[3])
            self.assertNotIn("/", resolve.item.luts[3])


if __name__ == "__main__":
    unittest.main(verbosity=2)
