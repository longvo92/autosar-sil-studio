# Product vision

Status: approved on 2026-12-22. This describes the target. M5, M6 and M8 are complete. Two proofs are open: the replay of a log from a real vehicle, and a colleague who finds a seeded fault without help, which ends M7; [PROJECT_CONTEXT.md](PROJECT_CONTEXT.md) lists what works today.

## Purpose

Replay recorded CAN data through the released AUTOSAR C code of one or more SWCs on a Windows PC, without MATLAB, and show where an output goes wrong or changes between releases.

Users are the owner and colleagues who test the same kind of software. Use as a portfolio project is secondary and does not drive scope.

## Why not Simulink SIL mode

Simulink SIL needs MATLAB and the model. This tool covers what is awkward there:

- the tester has no MATLAB license;
- several SWCs run connected together;
- the input is a recorded vehicle or bench log;
- the code under test is the exact released code, not a new generation.

A feature that serves none of these four needs a strong reason to be added.

## Main workflow

1. Import the composition ARXML and the Embedded Coder output folder of each SWC.
2. Choose a log (BLF or CSV), its DBC and the mapping file, or a written test case.
3. Run. Read the verdict and the list of assumptions.
4. Look at the signals in the scope and find the first wrong or changed tick.
5. Select **Debug here**. VS Code opens the C source, stopped at that tick.
6. Fix the model or the code outside this tool, regenerate, and rebuild and run again.
7. After every code generation, run all test cases against the accepted baseline, and accept the changes that are wanted.

The tool finds and explains problems. It never edits application code.

## Decisions

| Topic | Decision | Reason |
|---|---|---|
| Code under test | Embedded Coder AUTOSAR target only | All target code is generated; none is handwritten |
| Debugger | Hand over to VS Code; do not build one | VS Code already debugs C well, and an own debugger is the most expensive and riskiest part |
| Focus of the Studio | The values between the SWCs; what happens inside one is for the debugger (decided on 2027-01-01) | Two screens without layouts are easier to use than many views of the same values |
| Editing values or parameters | Not offered | Users change the source and rebuild |
| Calibration | `const volatile` and `#define` need no manifest support | Both take effect on rebuild |
| Regression | Compare with a baseline run of the previous release | Expected values rarely exist, and it avoids CAN timing and resolution noise |
| Test cases | Written as steps by a person or an AI, next to logs (decided on 2026-12-25) | A log shows what was driven, a test case what a requirement demands. The tool calls no AI itself, because it works offline |
| Signal mapping | Reuse the CAN Toolbox signal definitions file | Port names differ from DBC names, and the team already produces this format |
| Definitions reader | Copy it into `vendor/` with a sync check; no shared package | The tool stays self-contained, the reader changes rarely, and only log scenarios need its third-party packages |
| Inputs missing from the log | Constants from the mapping file | Nearly all inputs are on CAN |
| NvM and DEM | S/R ports are ordinary signals; C/S operations are external stubs | The handwritten service application is outside the test |
| IRV | Explicit access only (`Rte_IrvRead`, `Rte_IrvWrite`) | The owner can configure the models this way; implicit access can wait for a real need |
| PIM | Not supported; import rejects it | The company stack does not use it |
| Connections | Taken from the composition ARXML | It exists for the 5 to 50 SWCs; typing or guessing connections is not needed |
| Runnable order | Declared by the user in the project file | The owner decides the order. A new project proposes it from the execution order constraints of a timing ARXML, if there is one |
| Release of the SWCs | All SWCs of a run come from the same release | They are always released together, so the report does not list a version per SWC |
| Compiler | MSVC Build Tools, also for colleagues | The owner confirmed that the company license allows it. GCC can run projects, but not debug them |
| Colliding globals | Rename at compile time, only the symbols that several components define | One executable stays easy to debug, and no component is changed or left sharing a variable |
| User interface | PySide6 desktop application over the same engine as the CLI | Same stack as CAN Toolbox; the core stays headless |

## Verdicts

A run must never look better than its evidence.

| Verdict | Meaning |
|---|---|
| PASS | Every expected value was checked and matched |
| FAIL | At least one expected value did not match |
| UNCHANGED / CHANGED | Result against a baseline. It says nothing about correctness |
| NOT CHECKED | The run finished without expected values or a baseline |
| ERROR | Import, build, input or execution failed |

- Every report lists the inputs that were held constant or had no samples.
- A baseline stores its input values, its schedule and fingerprints of its log, DBC and mapping. If the schedule or an input value differs, the comparison is refused. Other files that give equal input values are accepted and named in the report.
- The CLI keeps stopping at the first mismatch. The GUI continues to the end to show the whole plot; the verdict is still FAIL.

## Mapping file

CAN Toolbox definitions (Excel, CSV, YAML, JSON, TXT) fit without a new format: `Interface` is the port, `Data Element` the data element, and `Side` selects inputs or outputs. `CAN Signal`, `Message`, `Value Map`, `Formula`, `Constant` and `Datatype` keep their meaning.

One rule must differ. CAN Toolbox fills an element that has no CAN signal, or no samples, with a default. Here that would hide a missing input, so an input with neither a signal nor a constant is an error.

## Log replay rules

The first BLF adapter, from M4, reads raw unsigned fields of up to 16 bits without a DBC and needs exactly one sample per tick. Log scenarios, from M6, add what real logs need:

- DBC decoding with scaling, signed and floating-point signals;
- sample-and-hold, because messages have different cycle times;
- a defined value before the first sample, listed in the report;
- a warm-up period that is replayed but not judged, because filters and integrators in the ECU were already running.

Comparing directly with logged ECU outputs is a later option. It also needs a time tolerance and CAN resolution handling. Until then, logged outputs can be plotted but not judged.

## Scale

A typical test connects 5 to 50 SWCs, with a fastest period of 10 ms. Logs last about 1 minute and at most 5 minutes, which is 6,000 to 30,000 ticks. This has consequences:

- **Global symbols can collide.** Generated C has non-static globals, and calibration names such as `DIAG_ENA_C` carry no model prefix. Uninitialized globals are worse: the linker can merge them silently, so two SWCs share one variable. The build finds such names and keeps them apart.
- **Connections come from the composition ARXML.** Ports it leaves unconnected are listed in the report; an unconnected input needs a log signal or a constant.
- **One broken SWC must not hide the others.** Import reports the problems of all SWCs in one pass.
- **Traces get large.** As an estimate, 50 SWCs with 40 signals of 4 bytes over 30,000 ticks give about 240 MB. The trace needs a binary format, and the scope loads only the selected signals.

## What real generated code needs

Observed in local synthetic Embedded Coder R2024a output of the AUTOSAR Study project:

| Finding | Support today |
|---|---|
| `SensorAdapter_SWC` has 34 explicit S/R points and ran after a custom script built its manifest | Imported from its unchanged folder, without a script |
| Application initial values and an external platform `uint8` stopped direct ARXML import | Supported for scalar values |
| `Controller_SWC` runs at 10 ms and 100 ms and passes IRVs with `Rte_IrvIRead` and `Rte_IrvIWrite` | Several periods and explicit scalar IRVs are supported; implicit IRV access is rejected |
| `Controller_SWC` calls NvM and DEM through C/S; NvM uses `void*` buffers | Operations are external stubs; `void*` arguments are not supported |
| `Controller_SWC` uses `Rte_Pim` for its NvM buffers | Rejected, and stays so |
| The composition of these SWCs with `Controller_SWC` stops at the first problem, its PIM, with a file and line | Still rejected, with all problems in one pass |
| The composition also has a timing ARXML with an execution order constraint for the periodic runnables | Used to propose the order of a new project |
| Target SWCs often use `sint16` and `uint32` (stated by the owner) | Supported, with the other integers of up to 32 bits |

## Roadmap

M5 runs real SWCs, M6 replays CAN logs and compares releases, M7 adds the scope, and M8 adds **Debug here**. Contents and completion conditions are in [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md).

## Out of scope

- An own C debugger, code editor or parameter tuning.
- Handwritten SWCs, PIM, implicit S/R and IRV, mode switches, queued S/R and asynchronous C/S.
- Simulating NvM, DEM or other BSW behavior. Stubs return configured values.
- MF4 input, live CAN and hardware.
- Claims about target timing, OS preemption, compiler ABI or functional safety.

## Open questions

None. The two questions of the first version, mixed releases and the license of the Build Tools, are answered under [Decisions](#decisions).
