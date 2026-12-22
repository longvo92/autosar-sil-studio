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

M5 to M8 follow [PRODUCT_VISION.md](PRODUCT_VISION.md). M5 is in progress; M6 to M8 are not started. Each one ends with a condition that can be demonstrated. Do not start the next one before it is met.

## M5 · Run real SWCs

Signed and 32-bit integers, explicit IRV, NvM and DEM operations, import from the Embedded Coder folder, and connections between many SWCs.

In progress: signed and 32-bit integers, the all-problems ARXML report, the CMake lookup, scalar application initial values, unconnected required ports, constant stub responses, the per-run assumption list, explicit IRV and import from unchanged Embedded Coder folders are done; NvM operations, isolation of colliding global symbols and the 50-SWC run are not started.

The acceptance model is a new synthetic SWC from the owner. It has no PIM and uses explicit IRV, `sint16`, `uint32`, two periods, a DEM operation and a `const volatile` parameter. `Controller_SWC` becomes a negative test: it must be rejected for PIM and implicit IRV.

Done when:

- the acceptance SWC and `SensorAdapter_SWC` import, build and replay together from their unchanged folders, without a per-SWC script;
- a generated project of 50 connected SWCs builds and replays 30,000 ticks, with build and replay times recorded;
- unsupported features and symbol collisions are reported with their source location.

## M6 · Replay CAN logs and compare releases

DBC decoding, the mapping file, sample-and-hold, constants, warm-up, NOT CHECKED, and baselines. CLI only.

Done when a 5-minute synthetic BLF with mixed cycle times replays, and a deliberate code change is reported as CHANGED with the first changed tick and signal.

## M7 · Scope

A trace of RTE signals and a PySide6 application to open a project, run it and plot signals, expected values, baseline and logged values. The first mismatch is one click away.

Done when a colleague installs it and finds a seeded fault without help from the owner.

## M8 · Debug here

A debug build without optimization, and VS Code opened at the selected tick.

Start with a short trial using MSVC and VS Code. Done when a tick selected in the scope stops in the right runnable, with local variables and `const volatile` parameters visible.
