# Optional two-filament Bambu Studio project

Bob's core 3MF describes meshes and display colours, not a printer or AMS configuration.
`tools/bob_bambu_project.py` replaces the placeholder meshes in a local Bambu Studio-saved
project with Bob meshes. Python 3.8+ standard library only; it does not start the slicer.
It does not require a hardware connection.

Prepare a one-plate project in Bambu Studio with one multipart object, a single-nozzle machine,
and two distinct configured filament colours. Put at least one normal part in each filament
slot. Give each normal or infill-modifier volume a unique name. If using an infill modifier,
set its sparse infill density in the template. Use simple, expendable placeholders, then save
the project as a local 3MF. The supported layout stores the parts in one external Bambu 3MF
component model. Other layouts and volume roles are rejected.

```sh
bob eval --scene --out model.3mf model.pipe
python3 tools/bob_bambu_project.py model.3mf template.3mf bob-project.3mf \
  --map '{"body":"body_1","trim":"trim_1","dense":"dense_1"}'
bambu-studio --arrange 0 --orient 0 --slice 0 --export-3mf checked.3mf bob-project.3mf
```

The mapping goes from each Bob part name to exactly one placeholder name. Use matching Bob
display colours for the normal volumes; the modifier's colour is irrelevant. The companion
keeps Bob's millimetre vertices and triangle order, not the placeholder placement. Position the
original Bob model for the actual target bed before converting, or arrange it in Bambu Studio
afterwards. It preserves template machine, process, and filament settings, the two slot
assignments, and optional local infill densities. It does not copy placeholder meshes, slice
data, screenshots, source filenames, or author metadata. Other object and plate overrides are
not copied. Use a shareable template: the output retains the project's settings, which may
include custom G-code and notes. The output path must not exist.

This prepares an unsliced project; it does not send a print, operate an AMS, or validate a
physical machine. Bambu Studio may adjust placement and uses its own mesh precision, so inspect
the sliced result. Verified with Bambu Studio 02.09.02.65 on Linux, single-nozzle P1S profile,
two red/blue PLA slots, and an 85% infill modifier. For the optional test, set `BOB`,
`BAMBU_STUDIO`, and `BAMBU_TEMPLATE` to local paths and run
`python3 bench/test_bambu_project.py -v`. The fixture template must have normal placeholders
`body_1` (red slot 1), `trim_1` (blue slot 2), and `dense_1` (85% modifier), with arbitrary
original geometry different from the Bob fixture. The tests generate Bob geometry themselves,
reopen and slice the resulting project with real Bambu Studio, and compare both sets of world
triangles, the slot assignments, and the modifier.
