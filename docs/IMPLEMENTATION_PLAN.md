# Implementation plan

## M0 · Existing smoke test

Completed on Windows with CMake 3.31.6-msvc6 and MSVC 19.44.35228.0.

Reproduce five ticks, five tests and a nonzero result on a deliberately wrong expected value. Record the host compiler. Windows verification requires a Windows run.

## M1 · Reuse one build across scenarios

Implemented and verified on Windows with CMake and MSVC.

Move CSV values out of generated C. Keep Python validation, emit a compact validated dataset and use a C loop over ticks. Add repeated --scenario arguments. Compile once per project, launch a fresh process for each scenario. Test A/B/A with different lengths, a static counter, failed service and wrong expected output. Require identical A traces and one compile. Preserve the default command.

## M2 · Multiple architectures and C/S

Implemented and verified on Windows with CMake and MSVC. The independent composition includes two instances of the same worker source and explicit S/R and C/S connectors.

Add an independent synthetic composition with colliding short API names. Generate per-SWC headers and unique implementation symbols. Resolve connectors by instance and operation. Test internal synchronous calls, external IN/OUT/INOUT stubs, call recording, error handling and fan-out. Reject ambiguous bindings. Add init events, offsets and explicit order validation.

## M3 · ARXML subset

Implemented and verified on Windows with CMake/MSVC and optional clang-tidy 19.1.5. The imported nested composition matches the independent JSON fixture and produces the same native replay trace.

Introduce a typed intermediate model shared by JSON and ARXML adapters. Resolve namespace-aware references across files, composition delegation, ports, data elements, implementation types and runnable events. Compare the imported manifest against a hand-reviewed synthetic fixture. Report unsupported features with source location. Add arrays, records and typedefs incrementally. Validate C prototypes with optional Clang tooling.

## M4 · Regression and diagnostics

Implemented and verified on Windows with CMake/MSVC, python-can 4.6.1 and optional LLVM 19.1.7. The regression suite verifies staged replay, cache reuse and invalidation, BLF-to-CSV dataset equivalence, comparison and JUnit failure reporting, and merged native coverage across multiple scenarios.

Separate code generation, build and replay CLI stages. Cache by source, header, manifest, compiler and flags. Add batch inputs, BLF adapter, exact and per-signal comparison policies, JUnit output and optional LLVM coverage. UI work was deferred to M7.

# Next milestones

M5 to M8 follow [PRODUCT_VISION.md](PRODUCT_VISION.md). M5 and M6 meet their completion conditions. M7 is implemented, but its completion condition is still open; M8 was started before that by decision of the owner and meets its condition. Each one ends with a condition that can be demonstrated. Do not start the next one before it is met.

## M5 · Run real SWCs

Signed and 32-bit integers, explicit IRV, NvM and DEM operations, import from the Embedded Coder folder, and connections between many SWCs.

Implemented: signed and 32-bit integers, the all-problems ARXML report, the CMake lookup, scalar application initial values, unconnected required ports, constant stub responses, the per-run assumption list, explicit IRV, import from unchanged Embedded Coder folders, isolation of colliding global symbols, quiet replay and project creation. NvM operations with `void*` buffers are not supported; `Controller_SWC`, the sample that uses them, is rejected.

The acceptance model is a new synthetic SWC from the owner. It has no PIM and uses explicit IRV, `sint16`, `uint32`, two periods, a DEM operation and a `const volatile` parameter. `Controller_SWC` becomes a negative test: it must be rejected for PIM and implicit IRV.

Done when:

- the acceptance SWC and `SensorAdapter_SWC` import, build and replay together from their unchanged folders, without a per-SWC script;
- a generated project of 50 connected SWCs builds and replays 30,000 ticks, with build and replay times recorded;
- unsupported features and symbol collisions are reported with their source location.

Results, on Windows with CMake and MSVC 19.44:

- Acceptance: met. `SensorAdapter_SWC` and the acceptance SWC import, build and replay together from their unchanged folders. The delivered scenario of 600 ticks passes with a hand-written project and with one from `--create-project`, both with the same trace, and the source files keep their checksums.
- 50 SWCs: met with the synthetic composition of `scripts/scale_check.py`: 150 runnables, 203 signals, 253 columns, 30,000 ticks and 4 symbols that every component or its shared folder defines. Import 3.0 s, generation 2.2 s, first build 74.4 s, second build from the cache 7.6 s, replay 29.7 s with the full trace and 8.9 s quiet (both including CSV validation), executable 256 KiB. The test suite runs the same check with 5 SWCs and 200 ticks. Times are of one run on one PC.
- Reporting: met. Unsupported features are reported with ARXML file and line; `ClassicSample` is rejected, among other features for the PIM and implicit IRV of `Controller_SWC`. Colliding symbols are isolated and listed in `symbols.json` with their components and source files; a use that cannot be isolated is an error that names them. Source locations of symbols are files, without line numbers.

The results above were not repeated with GCC or Clang. Since then CI runs the test suite, with its small synthetic projects, on Linux with GCC as well.

## M6 · Replay CAN logs and compare releases

DBC decoding, the mapping file, sample-and-hold, constants, warm-up, NOT CHECKED, and baselines. CLI only.

Done when a 5-minute synthetic BLF with mixed cycle times replays, and a deliberate code change is reported as CHANGED with the first changed tick and signal.

Implemented: log scenarios with a DBC and a CAN Toolbox definitions file (reader vendored in `vendor/`), physical scaling from the ARXML CompuMethods, sample-and-hold, constants, warm-up, NOT CHECKED, recording and baselines.

Results, on Windows with CMake and MSVC 19.44, python-can 4.6.1 and cantools 41.3.1:

- Met with `scripts/log_check.py`: a 5-minute log of 300,000 frames at about 1,000 per second (2.2 MB), most of them not needed, replays as 30,000 ticks. A lowered torque limit is reported as CHANGED at 22,530 ms in `Out_Torque`, the tick that follows from the logged torque. Decoding 0.9 s, build 4.0 s, replay with saving the baseline 0.1 s, comparison 0.05 s, baseline 208 KiB. Times are of one run on one PC.
- Acceptance SWCs: the delivered CSV scenario saved as a baseline passes, a BLF written from its inputs is UNCHANGED against it, and a copy of the code with `TORQUE_STEP_C` 12 instead of 10 is CHANGED at 650 ms in the torque command, where the rate limiter first acts.
- The comparison reads and compares rows that differ column by column: 3.7 s for 450 columns over 30,000 ticks when every row differs.

The results above were not repeated with GCC or Clang; CI runs the tests of log scenarios and baselines on Linux with GCC as well.

Open: no log from a real vehicle or bench was replayed. The first attempt of the owner stopped with errors while importing the BLF.

## M7 · Scope

A trace of RTE signals and a PySide6 application to open a project, run it and plot signals, expected values, baseline and logged values. The first mismatch is one click away.

Done when a colleague installs it and finds a seeded fault without help from the owner.

Implemented: the result file (`--save-result`) with IRVs, expected values, the baseline comparison, logged outputs and a description of the composition; ASW SIL Studio with the verdict bar, signal list, scope, values, runnables and calls, mismatches, assumptions, connections, output, the dialogs for a new project and a new log scenario, export; and `scripts/build_studio.py` for one executable.

Open: the completion condition. The owner reports that a colleague can run the application. That a colleague found a seeded fault without help is not recorded.

The window was redesigned after M8 so that every step names the next one. Steps counted by `tests/test_studio_flow.py`, before and after: new project to first plot 6 and 3, next CAN log with the same DBC files 7 and 3, FAIL to the C statement 3 and 2, comparison with an earlier release 4 and 3. The owner tried the first part of it. Counts do not show that the window is understood; the completion condition is still open.

Results of the first version, on Windows with CMake and MSVC 19.44, Python 3.14, PySide6 6.11.3 and pyqtgraph 0.14.0, rendered without a screen:

- 50 SWCs of `scripts/scale_check.py` over 30,000 ticks: a result of 26 MB with 503 columns is read in 0.14 s and shown in 0.2 s; 20 lanes added one by one in 2 s; with 20 lanes a redraw takes about 60 ms after moving the cursor, 75 ms after zooming and 120 ms after panning. Times are of one run on one PC.
- `SilSample`: PASS with the delivered scenario. A seeded fault, the hysteresis of `SilControl_Slow` 2 K instead of 5 K, is not detected by that scenario, which cools from 108 to 104 degrees C. With 106 instead of 108 degrees C it is FAIL at 3410 ms in `P_Status_DE_OverTemp`, written by `SilControl_SWC`.
- The executable (112 MB) ran the demo through `--cli` and an example run through its window, without Python on `PATH`, on the PC that built it. It was not tried on a PC without Python.

## M8 · Debug here

A debug build without optimization, and VS Code opened at the selected tick.

Start with a short trial using MSVC and VS Code. Done when a tick selected in the scope stops in the right runnable, with local variables and `const volatile` parameters visible.

Implemented: `--debug NAME --debug-ms N` and **Debug here** in the Studio, for signals, inter-runnable variables, client operations and runnables; see [Debug sessions](TECHNICAL_DECISIONS.md#debug-sessions).

Results, on Windows with MSVC 19.44, VS Code 1.151.1 and the Microsoft C/C++ extension 1.35.6:

- Seeded fault of M7 in `SilControl_SWC`: from the first mismatch at 3410 ms, VS Code showed `SilControl_SWC.c` at the statement that writes `P_Status_DE_OverTemp`, with all locals and `TEMP_LIMIT_C` = 1500. For `IRV_OverTemp`, last written at 3400 ms, the locals 106 and 110 degrees C showed the wrong hysteresis. Step Over went on in the C source. An extension script pressed the keys; no person has used it yet.
- The tests run the sessions under a small debugger and check file, line and number of stops, also for two instances of one source file.

## M9 · Written test cases

Test cases beside logs, written by a person or an AI, and a report per release.

Implemented: the JSON format, its checks and its place in the command line, JUnit, baselines, the result file and the Studio, tolerances in value and time, a table in the Studio to write them, the conversion of a log scenario into a test case, a suite over a folder with an HTML report against the last release, its list in the Studio with every result to look at and to debug, and a signal catalog, a check without a build and drafts for test cases that an AI writes; see [Test cases](TECHNICAL_DECISIONS.md#test-cases).

Excel import supports the explicit [steps-v1 profile](TECHNICAL_DECISIONS.md#excel-import).
The next step is a MATLAB reader and MIL run of the same workbook. SIL results alone do not establish MIL parity.

Windows checks with synthetic fixtures, MSVC 19.44.35228.0 and Python 3.14:

- The ARXML consumer with OFFSET 0.005 and no sidecar offset made 0, 1, 0 and 1 remote calls at
  0, 5, 10 and 15 ms. The Excel case imports to equivalent JSON and CSV. Native replay passed 12 checks,
  including two Report.Send calls per activation. Changing the expected betaResult at 5 ms from 272
  to 273 failed replay.
- A Studio synthetic failure selected Out_Value at tick 25 (250 ms). Using Studio's debug arguments
  and the generated launch configuration, the Windows debugger resolved ctrl.c line 10. A temporary
  VS Code 1.151.1 extension launched cppvsdbg and read the live stack at the same line above
  sil_replay_dispatch. In a separate offscreen Qt run, clicking Debug here produced a configuration
  that stopped at the same line under the Windows debugger. The VS Code launcher was wrapped to use
  a temporary profile. The repeat VS Code sessions were cancelled before locals could be verified.
  The M7 unaided colleague trial remains open.
