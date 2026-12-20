"""Run native STEP export and reopen it with independent OpenCascade bindings."""
import json
import math
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from OCP.Bnd import Bnd_Box
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GeomAbs import GeomAbs_Plane
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader, STEPControl_Writer
from OCP.TopAbs import TopAbs_SOLID, TopAbs_FACE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS

ROOT = Path(__file__).resolve().parents[1]
BOB = Path(os.environ.get("BOB", ROOT / "bazel-bin/bob")).resolve()


def reopen(path):
    reader = STEPControl_Reader()
    assert reader.ReadFile(str(path)) == IFSelect_RetDone
    assert reader.TransferRoots() > 0
    shape = reader.OneShape()
    assert BRepCheck_Analyzer(shape).IsValid()
    results = []
    solids = TopExp_Explorer(shape, TopAbs_SOLID)
    while solids.More():
        solid = solids.Current()
        box = Bnd_Box()
        BRepBndLib.AddOptimal_s(solid, box, False, False)
        lo, hi = box.CornerMin(), box.CornerMax()
        volume = GProp_GProps()
        BRepGProp.VolumeProperties_s(solid, volume)
        center = volume.CentreOfMass()
        fs = TopExp_Explorer(solid, TopAbs_FACE)
        faces = 0
        while fs.More():
            face = (getattr(TopoDS, "Face_s", None) or TopoDS.Face)(fs.Current())
            assert BRepAdaptor_Surface(face).GetType() == GeomAbs_Plane
            faces += 1
            fs.Next()
        results.append(((lo.X(), lo.Y(), lo.Z(), hi.X(), hi.Y(), hi.Z()),
                        volume.Mass(), (center.X(), center.Y(), center.Z()), faces))
        solids.Next()
    return shape, sorted(results)


class StepExport(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "Bob model.step"

    def run_bob(self, script, path=None, *opts):
        return subprocess.run([str(BOB), "eval", "--full", "--out", str(path or self.path),
                               *opts, "-"], input=script, cwd=self.root, text=True,
                              capture_output=True, timeout=40)

    def export(self, script, path=None, *opts):
        run = self.run_bob(script, path, *opts)
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
        report = json.loads(run.stdout)
        self.assertTrue(report["ok"])
        self.assertTrue((path or self.path).read_bytes().startswith(b"ISO-10303-21;"))
        return report

    def preserved(self, script, error):
        self.path.write_bytes(b"previous output")
        run = self.run_bob(script)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn(error, run.stderr + run.stdout)
        self.assertEqual(self.path.read_bytes(), b"previous output")

    def roundtrip(self):
        shape, solids = reopen(self.path)
        writer = STEPControl_Writer()
        self.assertEqual(writer.Transfer(shape, STEPControl_AsIs), IFSelect_RetDone)
        saved = self.root / "reopened.step"
        self.assertEqual(writer.Write(str(saved)), IFSelect_RetDone)
        _, again = reopen(saved)
        self.assertEqual(len(solids), len(again))
        for (b, v, c, n), (bb, vv, cc, nn) in zip(solids, again):
            self.assertEqual(n, nn)
            self.assertAlmostEqual(v, vv, places=6)
            for coord, other in zip(b + c, bb + cc):
                self.assertAlmostEqual(coord, other, places=7)
        return solids

    def test_rotated_translated_cm_box_and_deterministic_bytes(self):
        script = 'units("CM"); block=box(2,3,4,at=(2,4,6),rot=(0,0,90))'
        self.export(script)
        step = self.path.read_bytes()
        self.export(script)
        self.assertEqual(step, self.path.read_bytes())
        self.assertIn(b"MANIFOLD_SOLID_BREP('block'", step)
        b, v, c, n = self.roundtrip()[0]
        self.assertEqual(n, 12)
        self.assertAlmostEqual(v, 24000)
        for coord, expected in zip(b + c, (5,30,40,35,50,80,20,40,60)):
            self.assertAlmostEqual(coord, expected)

    def test_keeps_a_low_sided_cylinder_faceted(self):
        data = self.export('units("cm"); fixture=cyl(2,3,segs=6,at=(6,3,2),axis=y)')
        (b, v, c, n), = self.roundtrip()
        p = data["parts"]["fixture"]
        self.assertEqual(n, p["tris"])
        self.assertAlmostEqual(v, p["volume"] * 1000, places=5)
        self.assertFalse(math.isclose(v, math.pi * 20 * 20 * 30))
        for coord, expected in zip(b, p["bbox_min"] + p["bbox_max"]):
            self.assertAlmostEqual(coord, 10 * expected, places=6)
        for coord, expected in zip(c, (60,30,20)):
            self.assertAlmostEqual(coord, expected, places=6)

    def test_last_part_scene_and_stp_suffix(self):
        script = 'units("mm"); left=box(2,3,4,at=(1,2,3)); right=box(2,3,8,at=(14,2,3))'
        path = self.root / "last.STP"
        self.export(script, path)
        _, solids = reopen(path)
        right, = solids
        self.assertAlmostEqual(right[1], 48)
        self.export(script, self.path, "--scene")
        for name in (b"left", b"right"):
            self.assertIn(b"MANIFOLD_SOLID_BREP('" + name + b"'", self.path.read_bytes())
        _, solids = reopen(self.path)
        self.assertEqual(len(solids), 2)
        for solid, expected in zip(solids, ((24, 1), (48, 14))):
            self.assertAlmostEqual(solid[1], expected[0])
            self.assertAlmostEqual(solid[2][0], expected[1])

    def test_rejects_inward_zero_and_inconsistent_meshes(self):
        fixture = self.root / "mesh.obj"
        faces = "f 1 2 3\nf 1 4 2\nf 1 3 4\nf 2 4 3\n"
        for fourth in ("0 0 10", "2 2 0"):
            with self.subTest(fourth=fourth):
                fixture.write_text(f"v 0 0 0\nv 10 0 0\nv 0 10 0\nv {fourth}\n" + faces,
                                   encoding="ascii")
                self.preserved('units("mm"); p=load("mesh.obj")', "STEP: need positive volume")
        fixture.write_text("v 0 0 0\nv 10 0 0\nv 0 10 0\nv 0 0 10\n" +
                           faces.replace("f 1 2 3", "f 1 3 2"), encoding="ascii")
        self.preserved('units("mm"); p=load("mesh.obj")', "STEP: need a closed consistently wound shell")

    def test_rejects_open_disconnected_and_empty_parts(self):
        fixture = self.root / "mesh.obj"
        fixture.write_text("v 0 0 0\nv 10 0 0\nv 0 10 0\nf 1 2 3\n", encoding="ascii")
        self.preserved('units("mm"); p=load("mesh.obj")', "STEP: need a closed consistently wound shell")
        self.preserved('units("mm"); p=join(box(3),box(3,at=(10,0,0)))',
                       "STEP: need one edge-connected shell")
        self.preserved('units("mm"); p=box(1)|cut(box(2))', "STEP: no triangles")
        self.path.unlink()
        run = self.run_bob("a=1", self.path, "--scene")
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("STEP: no parts", run.stderr + run.stdout)
        self.assertFalse(self.path.exists())

    def test_refuses_coordinates_after_unit_conversion_without_truncation(self):
        self.preserved('units("m"); p=box(2,3,4,at=(1000,0,0))',
                       "STEP: coordinates must be finite")
        self.preserved('units("mm"); p=box(2,3,4,at=(1e308*1e308,0,0))',
                       "STEP: coordinates must be finite")

    def test_refuses_triangles_below_step_tolerance_and_over_budget(self):
        self.preserved('units("mm"); p=box(2,3,0.0000001)', "STEP: triangle altitude")
        self.preserved('units("mm"); p=sphere(12,segs=210,rings=100)', "STEP: model exceeds")


if __name__ == "__main__":
    unittest.main()
