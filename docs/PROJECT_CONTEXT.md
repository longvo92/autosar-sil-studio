# Project context

Build a reusable host-based test tool for AUTOSAR Classic application C across multiple compositions. Primary deployment is Windows with CMake and MSVC on a managed workstation. Linux CI provides a second build. Keep runtime execution independent of MATLAB and production BSW.

This is a standalone public starter. All example code and vectors are synthetic. No prior private source, tool configuration or project data is included. If adapting to an existing internal generator, compare its manifest, connectivity, build and scheduler contracts before replacing modules. Keep internal adapters in the approved environment.

The target product, its users and its decisions are in [PRODUCT_VISION.md](PRODUCT_VISION.md).

## Scope

This section describes what is implemented today. Planned extensions are in [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md).

- Explicit unqueued S/R uses shared typed cells and supports fan-out. Instance-scoped RTE headers support internal synchronous C/S dispatch and external IN, OUT and INOUT stubs, with per-call recording and tick-exact checks.
- Replay supports multiple validated CSV scenarios per native build, with a fresh process and C static storage for every scenario.
- Init and periodic events support explicit order and offsets. JSON and ARXML adapters share a typed composition model. The ARXML subset resolves nested composition connectors, implementation types and runnable events across files. The supported replay values are uint8, uint16, uint32, sint8, sint16, sint32, boolean and finite float32 leaves of aliases, fixed arrays, and records.
- ARXML scalar initial values given as raw or application values are converted through IDENTICAL, LINEAR or TEXTTABLE CompuMethods. Unconnected required ports become external inputs or stubs, stubs can answer with a constant default, and every replay of a composition lists the inputs and responses that the scenario did not set.
- Regression workflows support separate generation, build and replay stages, optional native build caching, batch inputs, CSV/BLF mapping, explicit comparison policies, JUnit reporting and optional LLVM coverage.
- PIM, implicit S/R and implicit IRV are excluded. Explicit IRV is planned for M5 and unsupported until then. Queued S/R and asynchronous C/S are deferred pending explicit requirements. Reject these modes during import.
- A host pass checks observed values for the configured schedule. It cannot validate target timing, compiler ABI, OS preemption, hardware behavior or safety qualification.
