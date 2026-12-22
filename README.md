# ASW SIL starter

Run AUTOSAR Classic application C on a PC with generated explicit RTE functions and a deterministic schedule. No MATLAB, commercial RTE, GUI or third-party Python modules are required.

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

Explicit scenario paths are relative to the current working directory (or absolute). If omitted, the scenario in `project.json` is used. All CSV inputs are validated before the build. Each scenario runs in a fresh native process and produces tick-exact results. The batch exits with a nonzero status if any scenario fails.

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

CSV remains the default. `--batch` accepts a JSON list of scenario paths, `--policy` defines per-signal comparisons, and BLF scenarios use an optional `python-can` adapter. `--coverage` enables optional LLVM coverage on direct Clang builds. See the [contracts](docs/TECHNICAL_DECISIONS.md) for the JSON formats and tool requirements.

## Use generated code

Point an ARXML project at unchanged Embedded Coder output. Nothing is written into those folders.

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

List every init and timing event in `schedule`, in execution order. To answer an unconnected service such as DEM, add `"responses": {"Controller_Port_Operation": {"status": 0}}`. An event missing from `schedule` is reported with its AUTOSAR path, and `--export-manifest` shows the service names.

Limits: the code must be generated for the word sizes of the host; PIM, implicit communication, queued S/R and asynchronous C/S are rejected; components that define the same global symbol do not link yet.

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
git add .github .gitignore AGENTS.md README.md docs examples sil*.py tests
git diff --cached --stat
git diff --cached
git commit -m "Add native ASW SIL starter and synthetic replay tests"
```

Create an empty GitHub repository, then replace OWNER and REPO in the remote URL.

```powershell
git remote add origin https://github.com/OWNER/REPO.git
git push -u origin main
```
