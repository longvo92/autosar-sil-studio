<h1 align="center">ASW SIL Studio</h1>

<p align="center">Run AUTOSAR Classic application C on a PC, with generated RTE functions and a deterministic schedule. No MATLAB, no commercial RTE.</p>

<p align="center"><a href="https://github.com/longvo92/autosar-sil-studio/actions/workflows/test.yml"><img alt="CI" src="https://github.com/longvo92/autosar-sil-studio/actions/workflows/test.yml/badge.svg"></a> <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue"> <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-green"></a></p>

<p align="center"><a href="#install">Install</a> · <a href="#use-the-studio">Studio</a> · <a href="#command-line">Command line</a> · <a href="docs/TECHNICAL_DECISIONS.md">Contracts</a></p>

![A failed run of a synthetic project: the first mismatch and the component that wrote it](docs/studio.png)

| Feature | What you get |
|---|---|
| Verdict | PASS, FAIL, UNCHANGED, CHANGED or NOT CHECKED, always with the assumptions behind it |
| Where it starts | The component in which a wrong value starts, beside the verdict; the system with the values between the components, and the path of the fault |
| Changes of a tick | Below the curves and the system: only the values that differ between the tick before and this one, in the order in which the components ran |
| Regression | One click runs all tests after a new code generation and names every output that changed since the accepted state |
| Debug here | VS Code stops in the C code where the selected signal is written, at the tick of the cursor |
| Projects | Created from Embedded Coder folders, with a proposed schedule |
| Inputs | Test cases in JSON, CSV scenarios, or a BLF log with DBC and a CAN Toolbox definitions file |

## Install

Needs Visual Studio 2022 Build Tools with MSVC, the Windows SDK and "C++ CMake tools for Windows", and Python 3.10+.

```powershell
pip install -r requirements-studio.txt
python -m studio
```

For a PC without Python, `python scripts/build_studio.py` builds `dist/AswSilStudio.exe`. That PC still needs the Build Tools.

## Use the Studio

1. Drop the codegen root on the window: the folder with the composition ARXML and the `*_autosar_rtw` folders. Check the proposed order of the runnables, because it matters.
2. Choose a scenario in the list on the left, or drop a BLF log. The DBC and definitions files of the last log are used again; **Edit log scenario** replaces a wrong one. **Check inputs** shows where every input of a log gets its values.
3. **Run** (F5). After a FAIL the first wrong signal is selected, and the verdict names the component in which the difference starts.
4. Below the curves stands what changed from the tick before to this one. **System** shows what feeds the component and who reads it; click a wrong input to follow it to its writer. **Fault path** (G) shows the components from the start of the difference to the selected signal on one time axis.
5. **Debug here** (F9), then F5 in VS Code: the program stops at the statement that writes the signal. Needs VS Code with the Microsoft C/C++ extension.

The Studio finds the component; what happens inside it is left to the debugger. So values that stay inside a component are only counted in the list of changes until **Internal** is checked. A legacy manifest such as `examples/demo` runs on the command line only.

### Check every new code generation

1. Keep the test cases in the folder `tests` beside the project file. It opens with the project, and a new test case is saved there. **Result** and **Test case** in the toolbar switch between the two screens.
2. **Run all** (Ctrl+F5), then **Accept as baseline...** in the menu of the list records the outputs of every test under `baselines/NAME`.
3. Generate the code again. The list of tests says that the code changed and offers to run all tests. Every test then tells two things apart: FAIL, an expected value does not hold, and CHANGED, an output differs from the accepted state.
4. Accept again when the changes are wanted. An accepted state is never written over, and a failed test gets no baseline.

The same check without the window, for a script or a build server; the exit code is 0 only if every test is good:

```
python sil.py project.json --suite tests --baseline baselines/NAME --junit report.xml
```

**Save as baseline** and **Compare with** show what a new release changes. The arrows in the verdict step through the differing samples. **Settings** opens the build log and the results of earlier single runs (a run of a whole test folder is kept in Tests and its report). **Settings > Save session** and **Restore session** bring an analysis back; SVG export writes the visible curves or system.

The box in the middle of the toolbar (Ctrl+K) finds commands, tests and signals by name. **Play** and the time slider below the curves walk through a loaded result. **Compare with > Plot only (display mode)** shows curves without verdicts, expected values or differences; runs compare and record as before, and errors and NOT CHECKED still show. **Settings > View > Theme** has a light and a dark look. F1 explains the verdicts and shortcuts.

## Command line

The command line needs no extra Python package for CSV scenarios and also runs with GCC on Linux (`--backend gcc`).

```powershell
python sil.py                                   # the demo
python sil.py --create-project my/project.json --root codegen/MySystem
python sil.py my/project.json --scenario codegen/MySystem/scenario.csv
python sil.py my/project.json --scenario drive.json --save-baseline baselines
python sil.py new/project.json --scenario drive.json --baseline baselines
python sil.py my/project.json --work-dir work --scenario drive.json --debug SpeedLimit --debug-ms 3410
```

Exit code 0 means passed or unchanged, 1 failed, changed or an error, 3 nothing compared. `python sil.py --help` lists batches, stages, caching, JUnit, policies and coverage.

A test case sets inputs in steps and says what the outputs must be, in physical values ([format](docs/TECHNICAL_DECISIONS.md#test-cases), [example](examples/mapping/plug.json)):

```json
{"steps": [
  {"time_ms": 0, "set": {"Speed": 95.5}, "expect": {"SpeedLimit": {"max": 80, "until_ms": 490}}},
  {"time_ms": 500, "set": {"Plug": true}, "expect": {"SpeedLimit": {"equals": 0, "within_ms": 20}}}]}
```

`"tolerance": 0.5` and `"time_tolerance_ms": 20` beside `equals` let the value be a little off, early or late. `--tolerance SpeedLimit=0.5` and `--time-tolerance-ms 20` do so for checks that say nothing; the report names every tolerance that was used.

The Studio writes the same file in a table with one row per step: **New test case...** (Ctrl+T). Type a part of a name into **Add signal...** to give a signal a column. The table marks wrong cells while you type, runs the file with F5 and shows which checks failed, with the curves below the table.

To read a test case without editing JSON, choose **Settings > View test case...** (Ctrl+Shift+V): one line per value, in words, with a search. A test case can also be a CSV file, to read and edit in a spreadsheet. It holds the same as the JSON file, with the description, requirement and tolerances above the steps, and works wherever a test case does. **Export test case...** or this command converts either form to the other:

```
python sil.py --convert-test plug.json --output plug.csv
```

Save it in the spreadsheet as "CSV UTF-8", with a point as the decimal separator.

For an Excel workbook, use the [steps-v1 profile](docs/TECHNICAL_DECISIONS.md#excel-import) and
[synthetic example](examples/composition/report-calls.xlsx). Import checks the case against the project.
Run the resulting file to get a verdict.

```
python -m pip install "openpyxl>=3.1,<4"
python sil.py examples/composition/project.json --import-excel examples/composition/report-calls.xlsx --excel-profile steps-v1 --output calls.json
python sil.py examples/composition/project.json --scenario calls.json
```

To make a test case from a log scenario, choose **Settings > Log to test case...** or run:

```
python sil.py project.json --log-to-test drive.json --output drive-test.json
```

It holds the same inputs in every tick, but names a value only where it changes. Change them and add what you expect; the log is not needed any more.

An AI, or anybody without the project, can write test cases from a catalog of the signals with their units, ranges and the rules of the format. The check needs no compiler:

```
python sil.py project.json --describe signals.json
python sil.py project.json --check-test new-test.json
```

`"draft": true` in a test case says that nobody has approved yet what it expects; reports repeat it.

For a release, run a whole folder of test cases and scenarios and keep its report:

```
python sil.py project.json --suite tests/release --html release-2.html --previous release-1.html
```

In ASW SIL Studio, **Tests > Choose test folder** lists the same tests. **Run all** runs them, a click on a test shows its curves with the first difference, and **Debug here** stops in its code.

A broken test does not stop the others. The report is one HTML file with every verdict, the requirements, the tolerances and what changed since the earlier report.

A log scenario is a JSON file next to the log:

```json
{"log": "drive.blf", "dbc": ["vehicle.dbc"], "signals": "signals.xlsx", "warmup_ms": 2000}
```

`signals` maps CAN signals and constants to the model. [examples/mapping](examples/mapping/README.md) is a runnable example
to copy, with an Excel file for sender-receiver data and for the answers of client-server operations.

## Limits

- Explicit, unqueued sender-receiver, synchronous client-server and explicit inter-runnable variables. PIM, implicit and queued communication and asynchronous calls are rejected.
- Code must be generated for the word sizes of the host.
- A pass on the PC says nothing about timing, the target compiler, the operating system or the hardware.
- Logged ECU outputs are shown, not judged. MF4 and live CAN are not supported.
- Debugging needs Windows with MSVC.

## Safety

The tool compiles and runs the C sources of a project: open only projects you trust. Keep original ASW read-only, and company files, logs and credentials out of public repositories.

More: [product vision](docs/PRODUCT_VISION.md), [scope](docs/PROJECT_CONTEXT.md), [contracts](docs/TECHNICAL_DECISIONS.md), [roadmap](docs/IMPLEMENTATION_PLAN.md). Run the tests with `python -m unittest discover -s tests -v`.

## License

[MIT](LICENSE)
