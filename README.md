# ASW SIL starter

Run AUTOSAR Classic application C on a PC with generated explicit RTE functions and a deterministic schedule. No MATLAB, commercial RTE or GUI is required, and CSV scenarios need no third-party Python modules.

## Quick start

Use Python 3.10+, CMake 3.20+ with CTest, and a C11 compiler. On Windows install Visual Studio 2022 Build Tools with MSVC, the Windows SDK and "C++ CMake tools for Windows"; that CMake is found without a PATH change. Run from the extracted repository root.

```powershell
python sil.py
python -m unittest discover -s tests -v
```

If Windows exposes Python through the launcher, use `py -3` instead of `python`. On Linux with GCC, `python3 sil.py --backend gcc` bypasses CMake for the demo. The test suite uses CMake. Ninja and LLVM are optional. Use a developer terminal if choosing Ninja with MSVC.

To replay several scenarios with one native build, repeat `--scenario` in execution order:

```powershell
python sil.py --scenario examples/demo/normal.csv --scenario examples/demo/normal.csv
```

Explicit scenario paths are relative to the current working directory (or absolute). If omitted, the scenario in `project.json` is used. All inputs are validated before the build. Each scenario runs in a fresh native process and produces tick-exact results. The exit code is 0 when everything passed or is unchanged, 1 for a failure, change or error, and 3 when a run had nothing to compare (NOT CHECKED).

Run the multi-instance example with S/R fan-out, internal and external synchronous C/S, and offset scheduling:

```powershell
python sil.py examples/composition/project.json
```

The trace includes each operation call, its input arguments, status and successful output arguments. Scenario assertions can also check call counts and recorded arguments.

The ARXML example imports a nested composition and implementation types from several files:

```powershell
python sil.py examples/arxml/project.json
python sil.py examples/arxml/project.json --export-manifest examples/arxml/resolved.json
```

The export is a standalone JSON representation when saved beside the referenced sources and scenario. Use `--check-prototypes` for optional Clang validation with `--clang clang-tidy` or a Clang executable path.

For regression runs with retained native builds:

```powershell
python sil.py --stage generate --work-dir out/sil
python sil.py --stage build --work-dir out/sil --cache-dir out/cache
python sil.py --stage replay --work-dir out/sil --junit out/results.xml
```

A port that a composition leaves unconnected becomes an input or a stub. To give a stub a constant answer, add `default` to the service in a JSON manifest, or `responses` to an ARXML project; its CSV columns then become optional. For a composition, each run lists under `Assumptions for <scenario>` what the scenario did not set, such as inputs held at their initial value.

CSV remains the default. `--batch` accepts a JSON list of scenario paths, `--policy` defines per-signal comparisons, `--warmup-ms` leaves the first part of a CSV run unjudged, and a raw BLF mapping uses an optional `python-can` adapter. `--coverage` enables optional LLVM coverage on direct Clang builds. See the [contracts](docs/TECHNICAL_DECISIONS.md) for the JSON formats and tool requirements.

## Use generated code

Start by creating a project from the codegen root, the folder that holds the composition ARXML export and the `*_autosar_rtw` folders. Nothing is written into those folders.

```powershell
python sil.py --create-project ../my-test/project.json --root ../codegen/MySystem
python sil.py ../my-test/project.json --scenario ../codegen/MySystem/scenario.csv
```

The folder of the new file must exist, and an existing file is never replaced. The command finds the composition, proposes a schedule and answers unconnected operations that return no data, such as a DEM report. Check the schedule: the output says which part comes from an execution order constraint of a timing ARXML and which part is only a proposal. It also lists the operations that still need a response. Add `--composition /Path/Name` when the root holds several compositions.

The created file is an ordinary ARXML project, which can also be written by hand:

```json
{
  "root": "../codegen/MySystem",
  "arxml": ["arxml"],
  "composition": "/Components/MySystem",
  "codegen": ["."],
  "schedule": [
    {"instance": "Controller", "event": "InitEvent", "order": 0},
    {"instance": "Controller", "event": "StepEvent", "order": 1}
  ],
  "scenario": "scenario.csv"
}
```

`root` holds the composition ARXML export and the `*_autosar_rtw` folders; `scenario` stays next to the project file. Each component finds its folder by the component ARXML inside it, and shared utilities come from `slprj/autosar/_sharedutils`. The build supplies the RTE, the AUTOSAR standard headers and empty memory maps; `stub` folders are ignored.

`schedule` lists every init and timing event in execution order. To answer an unconnected service such as DEM, add `"responses": {"Controller_Port_Operation": {"status": 0}}`. An event missing from `schedule` is reported with its AUTOSAR path, and `--export-manifest` shows the service names.

Components that define the same global, such as a calibration parameter or a shared utility of another release, keep their own copy: the build renames those symbols per component and lists them in `symbols.json` of the work directory.

For long runs add `--quiet`: the replay prints only failing lines, the verdict and the assumptions. `python scripts/scale_check.py --components 50 --ticks 30000` measures a synthetic composition of that size.

Limits: the code must be generated for the word sizes of the host; PIM, implicit communication, queued S/R and asynchronous C/S are rejected.

## Replay a CAN log

A project made from generated code can take its inputs from a BLF log. Install `python -m pip install python-can cantools` (add `openpyxl` or `PyYAML` for definitions in Excel or YAML), then describe the run in a JSON file next to the log:

```json
{"log": "drive.blf", "dbc": ["vehicle.dbc"], "signals": "signals.xlsx", "warmup_ms": 2000}
```

`signals` is the signal definitions file of CAN Toolbox: each input row maps a port and data element to a CAN signal or a constant. Then run:

```powershell
python sil.py ../my-test/project.json --scenario ../my-test/drive.json
```

The run lists what it held at an initial value, limited or skipped. Without a baseline it ends as NOT CHECKED: logged ECU outputs are not judged.

## Compare two releases

Save the outputs of the released code, regenerate or point the project at the new code, and compare with the same scenario:

```powershell
python sil.py ../old/project.json --scenario drive.json --save-baseline baselines
python sil.py ../new/project.json --scenario drive.json --baseline baselines --work-dir out/sil
```

The result is UNCHANGED, or CHANGED with the first changed tick and signal; `out/sil/changes.json` holds all changes. UNCHANGED does not prove that the behavior is correct. A comparison is refused when the inputs or the schedule differ. Both options also work with CSV scenarios, with or without `expect.` columns.

## What to expect

| ms | Sample | Bias | Service status | Result | Why |
|---:|---:|---:|---|---:|---|
| 0 | 5 | 3 | OK | 13 | Double then add |
| 10 | 7 | 2 | OK | 13 | Consumer idle |
| 20 | 9 | 2 | Error | 18 | Skip bias |
| 30 | 8 | 1 | OK | 18 | Consumer idle |
| 40 | 8 | 1 | OK | 17 | Double then add |

Change the last expected value in `examples/demo/normal.csv` to 99 and rerun to see a failing tick and nonzero exit. Restore 17 before committing.

## Adapt the demo

Copy either example outside this repository and update the manifest and CSV to match the source interfaces. Pass the full project.json path as the first argument. Only use trusted local projects because this tool compiles and executes their C sources. Keep original ASW read-only. Component sources must include their generated RTE header with matching signatures.

See [product vision](docs/PRODUCT_VISION.md), [scope](docs/PROJECT_CONTEXT.md), [contracts](docs/TECHNICAL_DECISIONS.md) and [roadmap](docs/IMPLEMENTATION_PLAN.md). The runner supports a defined explicit communication subset of AUTOSAR Classic.

## Publish and reuse

Keep public fixtures synthetic. Keep company files, mappings, logs and credentials in a separate authorized workspace. Ignore patterns are only a backup. Review staged files before pushing. Choose a license and confirm employer policies before distributing or importing this code. This starter does not assign a license.

```powershell
git init -b main
git add .github .gitignore AGENTS.md README.md docs examples scripts sil*.py tests
git diff --cached --stat
git diff --cached
git commit -m "Add native ASW SIL starter and synthetic replay tests"
```

Create an empty GitHub repository, then replace OWNER and REPO in the remote URL.

```powershell
git remote add origin https://github.com/OWNER/REPO.git
git push -u origin main
```
