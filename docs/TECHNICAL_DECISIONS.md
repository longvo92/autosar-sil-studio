# Technical decisions

Python generates temporary RTE headers, main.c and CMakeLists.txt. The CMake and direct GCC backends build one native executable per CLI invocation. Each scenario launches a fresh process with fresh C static storage. No Python packages need installation.

## Legacy manifest contract

- sources lists distinct C files underneath the manifest directory. Use unique, simple filenames. Include the generated Rte.h. Local headers of the same name can shadow it.
- cells maps shared uint16 storage names to initial values. Bind multiple readers to the same cell to model fan-out. Explicit writes become visible immediately. Read and write return E_OK in this slice.
- services declares external getters. Each call returns the tick's status and writes its uint16 OUT argument only on success. Repeated calls in a tick share the response.
- bindings maps globally unique Rte_Read_*, Rte_Write_* or Rte_Call_* symbols to [kind, target]. Use read, write or call. The demo has no per-instance namespace or full prototype validation.
- schedule lists [void_function_name, period_ms] pairs in execution order. All tasks start at zero. Use positive integer periods. The base tick is their GCD.
- scenario is a relative CSV path. Supply contiguous rows from zero at the base tick. set.NAME writes a cell, out.NAME and status.NAME configure services, expect.NAME compares a cell. Use integer values 0 through 65535 and status 0 or 1. At least one assertion column is required.

Inputs apply before dispatch. Checks run after all due runnables in CSV column order. A mismatch stops the current process. A batch continues through remaining scenarios and exits nonzero if any failed. Do not infer production scheduling from data dependencies alone.

## Composition manifest contract

The `components` object selects the instance-scoped manifest. See `examples/composition/project.json` for a complete independent example. All names are case-sensitive C identifiers, except qualified endpoints which have the form `instance.port.member`. Supported members are data elements or synchronous operations.

- `components` maps instance names to `sources`, optional `header` (default `Rte.h`), and optional `sr`, `cs`, `irv`, `includes` and `shared_sources` entries. Each instance has an isolated generated include directory. The header maps short RTE API names and declared runnable/server symbols to distinct generated C functions. Sources may be compiled in several instances when their other global symbols allow it. Application-local headers must not shadow generated headers. `sil_m2_` and `sil_replay_` are reserved implementation prefixes in this schema.
- `sr` maps `port.element` to `direction` (`read` or `write`), `api`, and optional implementation `type` (default uint16). `signals` maps cell names to a `readers` list, optional `writer`, and optional `initial` value (default zero). A signal without a writer is an external input and supports `set.NAME`; all signals support `expect.NAME`. One writer may feed several readers, or none for an unused output. Each declared endpoint must be connected exactly once with the correct direction and type.
- `cs` maps `port.operation` to exactly one client `api` or server C function `server`, plus an ordered `arguments` list of `[name, direction]` or `[name, direction, type]` entries. Directions are `in`, `out`, and `inout`. The default type is uint16. An IN scalar is passed by value; an IN aggregate is a pointer to const type. OUT/INOUT arguments are pointers to the corresponding type. All functions return `Std_ReturnType`. `services` maps connection names to a nonempty `clients` list and an optional `server` endpoint. All connected operation argument names, directions and types must match. Internal calls synchronously execute the server and propagate its actual return value.
- External services omit `server`. Each tick must supply `status.SERVICE` (0–255) and `out.SERVICE.ARG` values within the declared implementation type for every OUT and INOUT argument, even when idle or returning an error, unless the service has a `default`. Successful stubs assign all configured outputs; on nonzero status they preserve OUT and INOUT values. Input arguments are observed from real calls. A shared external service uses the same tick response for all its clients.
- `default` is `{"status": 0, "out": {"ARG": value}}` on a service without a server. `status` is 0–255; `out` gives every OUT and INOUT argument with the rules of a typed signal initializer and is omitted when there are none. The stub storage starts with these values and the matching columns become optional; a column overrides only its own field. Without a default a missing response stays an error.
- `signals` without a writer and `services` without a server accept `"unconnected": true`. It records that a required port has no provider, is kept by `--export-manifest` and only affects the assumption list.
- Calls are logged at invocation and completion, including client endpoint, incoming values, return status and successful outgoing values. Optional assertions are `expect.count.INSTANCE.PORT.OPERATION`, `expect.status.INSTANCE.PORT.OPERATION`, `expect.in.INSTANCE.PORT.OPERATION.ARG` and `expect.out.INSTANCE.PORT.OPERATION.ARG`. Counts reset per base tick; argument and status assertions use the last completed call of that tick. Output observations require success. Unavailable observations fail replay, including when a client is idle. Count overflow fails the process.
- `irv` maps inter-runnable variable names to `access`, optional `type` (default uint16) and optional `initial` (default zero). `access` lists `[runnable, "read"|"write"]` pairs; each gives `TYPE Rte_IrvRead_RUNNABLE_NAME(void)` or `void Rte_IrvWrite_RUNNABLE_NAME(TYPE value)`. Only scalars and aliases of scalars are supported. There is one cell per instance and variable, a write is visible at once and init runnables have access too. `expect.irv.INSTANCE.NAME` compares the cell after the tick; there is no `set.` column.
- Optional top-level `constants` maps names to integers from -2147483648 to 4294967295, defined as macros in `Rte_Type.h`. A name of a standard macro such as `E_OK` may only repeat its value.
- Optional top-level `root` (relative to the manifest folder, or absolute) is the folder that component `sources`, `includes` and `shared_sources` are relative to; they must stay inside it. Scenario paths stay relative to the manifest.
- `includes` lists include folders and marks a component as generated application code. Its compile order is the generated component folder, the generated root, then these folders. `shared_sources` are compiled once, however many instances list them.
- `schedule` entries specify `instance`, `runnable`, `event` (`init` or `periodic`) and a unique nonnegative `order`. Periodic entries also specify positive `period_ms` and optional nonnegative `offset_ms` (default zero). Events run in ascending order; init events must have orders before periodic events. In each scenario init executes once at time zero, after applying the first row and before periodic dispatch. Periodic events are due at their offset and at subsequent period intervals. The base tick is the GCD of periods and offsets, or 1 ms for init-only schedules. Each runnable has one explicit event in this slice; provided C/S server functions are invoked through their connectors.

### Global symbols

Components, and the shared utility folders they use, may define the same global. Initialized globals and functions would not link, and MSVC (and GCC with `-fcommon`) would silently merge uninitialized ones into one variable. With two or more separately compiled units, the build therefore compiles their objects, reads the symbol tables (COFF, also `/bigobj`, and ELF64) and renames only the names that several units define. Each unit has a force-included header in the build tree with `#define NAME sil_cINDEX_NAME` for a component, INDEX being its position in the manifest, or `sil_sINDEX_NAME` for a shared folder. Only the units with renames are compiled again, and the objects are checked once more before the link. Two instances of one source get separate state the same way. The headers are not part of the hashed generated sources.

- A component uses its own shared folders: the folders of its `shared_sources` and `includes`. A name that such a folder defines and the component does not follows the folder, renamed or not.
- A use of a name that the unit does not define and several others do is an error that names them, as is a name that two own shared folders of a component define.
- A use of a global of exactly one other component builds, with `component B uses SYMBOL of component A directly, outside the RTE`.
- Weak and COMDAT definitions that the linker may merge, such as compiler constants and inline library functions, are ignored, as are the uninitialized statics that MSVC keeps for inline functions. Inline functions with external linkage therefore stay one copy.
- A colliding name that is not a C identifier and an object that cannot be read are errors. Link time code generation (`/GL`, `-flto`) produces such objects, so it cannot be used when there are several units.

`symbols.json` in the work directory lists every renamed symbol with its components or shared folders and source files, and the direct uses. The report is stored with a cached executable and written again on a cache hit. Work directories of earlier versions build as before, without isolation.

The schema rejects unresolved, duplicated and direction-incompatible endpoints and operation signatures. Implicit, queued, asynchronous and PIM features are outside the supported composition schema. The native compiler checks the generated declarations against included application source. Optional `--check-prototypes` uses Clang or clang-tidy to elevate incompatible pointer types, missing prototypes and integer conversions to errors before building.

### Generated headers

A composition build provides `Platform_Types.h` (platform types including `sint64`, `uint64`, `float64`, and `TRUE`/`FALSE`; `boolean` is an 8-bit unsigned type), `Std_Types.h`, `Compiler.h`, `Rte_Type.h` and one RTE header per instance. `Rte_Type.h` holds the `RTE_E_*` codes of explicit communication, the manifest types and the constants. A component folder with its own copy of a standard header keeps using it. `Rte_Type.h` and the component header must not exist next to a source or in an include folder. A `MemMap.h` or `*_MemMap.h` that a source reaches and no folder provides is generated empty, without an include guard. For generated code, a quoted include that is neither found in the source folder, the include folders or the folders of `-I`/`/I` compiler arguments nor generated or part of the C library is reported with file and line before the build. Includes are scanned as text without evaluating preprocessor conditions.

Generated application code compiles with the default warnings of the compiler, and a call to an undeclared function is an error (`/we4013` or `-Werror=implicit-function-declaration`). The direct backend keeps `-Werror` for `main.c` and for components without `includes`, and links the math library outside Windows.

### Implementation types

Built-in types are `uint8` (0–255), `uint16` (0–65535), `uint32` (0–4294967295), `sint8` (-128–127), `sint16` (-32768–32767), `sint32` (-2147483648–2147483647), `boolean` (0–1) and finite IEEE 754 `float32`. These names are reserved: a manifest that declares its own type with one of them, such as an alias called `sint16`, fails with `Reserved type name`. Integer values are written as decimal digits with an optional leading `-`; `+`, fractions, blanks and out-of-range values fail. 64-bit integers and `float64` are unsupported; their three platform type names are reserved. Decimal input and expected floating values round to binary32. NaN, infinities and overflow are rejected. The optional `types` object declares aliases as `{"kind":"alias","target":"uint16"}`, fixed arrays as `{"kind":"array","element":"Alias","length":2}`, and records as `{"kind":"record","fields":[["member","Alias"]]}`. References resolve in dependency order and cycles fail. A typed signal initializer is a scalar, a full array list, or a record object with every member supplied.

Replay columns flatten aggregate scalar leaves using C member/index syntax, for example `set.Input.code`, `expect.Output.readings[0]` and `out.Service.result[1]`. Each configured expected or service response leaf must have a value on every tick. Aggregate S/R writes copy the entire object from a pointer to const type, and reads copy into a pointer to type. Arrays use pointers to the declared fixed-array typedef. Native data representation is preserved within generated C.

## ARXML adapter

The `arxml` sidecar schema is illustrated in `examples/arxml/project.json`, alongside a hand-reviewed `expected_manifest.json`. `arxml` lists relative input files or folders (all `*.arxml` directly in a folder, by name), `composition` is the absolute AUTOSAR path of the root composition, `instances` maps all leaf instance names to the source group and optional header, and `schedule` supplies an explicit order for each init/timing event by leaf instance and event short name. A periodic offset can be supplied as `offset_ms`. The adapter resolves timing periods from seconds to positive integer milliseconds. Nested instance names join prototype names with `__`. Optional `initials` supplies signal initial values using the resolved signal names, and optional `responses` maps resolved service names without a server to a `default` object. Unknown names and services with a server are problems.

The importer indexes absolute paths and DEST types across files with the AUTOSAR R4 namespace. It resolves assembly and delegation connectors across nested compositions, S/R data elements, C/S operations and argument directions, runnable symbols and operation-invoked events. Port connections use the same interface reference. External names are `ROOTPORT_MEMBER`; internal names are `PROVIDERINSTANCE_PORT_MEMBER`. A root required port denotes an external input/service and a root provided S/R port denotes an external output.

Explicit inter-runnable variables are imported with their `READ-LOCAL-VARIABLES` and `WRITTEN-LOCAL-VARIABLES` accesses. The API uses the short name of the runnable, not its symbol. `INIT-VALUE` follows the rules below, and the sidecar name in `initials` is `INSTANCE_IRVNAME`. An access to an undeclared variable or to one of another component, a repeated access of the same kind and an aggregate variable are problems; implicit variables are unsupported. A variable that is read and never written is legal and listed as an assumption.

Types of constant memories, static memories and included data type sets are resolved too, so that `Rte_Type.h` defines them; an unsupported one is a problem. `constants` comes from the `TEXTTABLE` CompuMethods of the used types. Each scale with a single value takes its name from `SYMBOL`, else `VT`, else `SHORT-LABEL`, whichever is the first usable C identifier; `TRUE`, `FALSE`, C keywords and a name that one table gives two values are skipped. A name with different values in two CompuMethods is a problem.

### Codegen folders

`codegen` lists folders that are searched recursively for `*_autosar_rtw` folders, skipping `stub`, `slprj` and `html`. Optional `root` (relative to the project file, or absolute) is the folder that ARXML, source and codegen paths are relative to and must stay inside; scenario paths stay relative to the project file. A folder belongs to a leaf instance when a `*_component.arxml` in it defines the component type of that instance. No match or several matches are a problem that names the type and the candidates. With `codegen`, `instances` is optional; an entry `{"sources": [...]}` or `{"codegen": "folder"}` overrides the search, and `shared_utils` overrides the shared utility folder.

The component in the codegen folder must agree with the composition export in ports and their interfaces, runnables and their accesses, events and inter-runnable variable declarations. UUIDs, comments, documentation and element order do not matter. The code is taken as all `*.c` directly in the folder except `ert_main.c`, with header `Rte_<component type>.h`. Nothing from a `stub` folder is used. The shared utilities are the nearest `slprj/autosar/_sharedutils` from the codegen folder up to the root (or the project folder). Only needed files are compiled: a reached shared `X.h` brings `X.c`, and `const_params.c` is added when a reached file mentions `rtCP_`. `--export-manifest` writes the chosen files as `sources`, `includes`, `shared_sources` and `root`; keep the exported file next to the project file.

### Unconnected ports

Required ports with neither a provider nor a root port, typically DEM and NvM, become external inputs (S/R) or external stubs (C/S) marked `unconnected`. An unconnected operation without a server call point gets no stub, because service interfaces declare many operations that a component never calls. Their names are `INSTANCE_PORT_MEMBER` of the outermost port of the delegation chain; two candidates at the same depth are a problem. A provided S/R port that ends without a reader is a signal with a writer only. An unconnected provided C/S port is a problem, because its server would never run, and so is a composition port that reaches no component.

### Initial values

A nonqueued `INIT-VALUE` is a scalar in one of three forms. A `NUMERICAL-VALUE-SPECIFICATION` is a raw value. An `APPLICATION-VALUE-SPECIFICATION` of category `VALUE` or `BOOLEAN` with one `V`, `VF` or `VT` is a physical value. A `CONSTANT-REFERENCE` uses the `VALUE-SPEC` of its `CONSTANT-SPECIFICATION`; cycles fail.

The CompuMethod of a physical value is the one of the data element, otherwise the first along its type: application type, mapped implementation type, then type references. No CompuMethod means identical.

- `IDENTICAL`: raw equals physical.
- `LINEAR`: one scale with two numerator values, one denominator value and nonzero n1 and d0. `COMPU-INTERNAL-TO-PHYS` is inverted; a lone `COMPU-PHYS-TO-INTERNAL` is applied directly. Scale limits are not checked.
- `TEXTTABLE`: `VT` selects the one entry with that text and equal limits. A number is accepted only as boolean 0 or 1.
- A boolean without a text table also accepts `true` and `false` in any letter case.

When the value and the CompuMethod both name a unit, the units must be equal; there is no unit conversion. The calculation is exact rational arithmetic on the decimal text. An integer result may miss an integer by at most 1e-6 raw units, to absorb rounded factors, and must fit the resolved type. A float32 result is rounded to binary32. Ports of one signal and the sidecar are compared after conversion.

A sidecar value replaces a form that is not read: an aggregate, another value specification or application value category, or another CompuMethod category. It never hides an invalid value of an accepted form. While other problems keep connections from being checked, unsupported forms are listed only if the sidecar has no `initials`.

Implementation data types support VALUE, TYPE_REFERENCE, fixed ARRAY and STRUCTURE categories. SW base types of size 8, 16 or 32 map to `uint*` with encoding NONE and to `sint*` with encoding 2C; size 1 or 8 with encoding BOOLEAN is `boolean`, and 32/IEEE754 is `float32`. Application data type references resolve through a unique implementation mapping. 64-bit integers, other floating types, variable-size arrays, pointers, queued/implicit communication, implicit inter-runnable variables, asynchronous calls, PIM and unsupported event types fail with an ARXML file and line. Externally invoked provided C/S ports and multiple events for a runnable are outside this subset. The importer validates its supported references and connectivity; it does not perform full AUTOSAR XSD validation. `--export-manifest` exports the validated resolved JSON. Both the imported and hand-authored JSON feed the same typed composition model.

### Import diagnostics

One import reports every independent problem, checked per file, component feature, port, connector, interface member, type, runnable, event, schedule entry, initial value and connection group. A single problem keeps the `file:line: message` form. Several are listed under `N problems found during ARXML import`, each once, ordered by the project's file list and then by line. Problems that only follow from another are left out, so fixing one can reveal more: unreadable or unindexable files and broken data type maps stop the import before instantiation, connections are checked only when every port, component prototype and connector resolves, and the schedule of an instance is checked only when all of its events are understood. A manifest is produced only when nothing was found.

### Project creation

`--create-project NEW.json --root DIR` searches the root for the composition export, outside `*_autosar_rtw`, `stub`, `slprj` and `html`, and takes the folder that holds it as the only `arxml` entry, so the interfaces, types, component and timing files must be in it too. Without `--composition` it takes the only composition that no other one contains. It writes `root` (relative to the new file, absolute across drives), `arxml`, `composition`, `codegen`, `schedule` and `responses`, never replaces a file and writes none when the import or the includes of the generated code have a problem.

The proposed schedule lists init events in composition order, then periodic events. `EXECUTION-ORDER-CONSTRAINT` successor references order the events they connect, also through runnables that are not periodic; references without a component instance apply within each instance of the type. Events that no constraint connects follow, shorter periods first, then composition order. Where the constraints leave two connected events open, the same rule decides. A cycle is a problem; nested element groups are unsupported. The output marks every entry as taken from the timing ARXML or as a proposal. `responses` gets `{"status": 0}` for unconnected operations without OUT and INOUT arguments; the other operations without a server are listed.

## Replay dataset

Repeat `--scenario` to override the manifest's default CSV with an ordered list of paths. Python validates each CSV before compiling and writes a temporary binary dataset. Generated C depends on the manifest and schedule, independently of scenario lengths, values or column order.

The private dataset layout is little-endian. A uint32 row count and uint32 column count precede one uint32 generated field ID per CSV column (excluding time_ms). The remaining data is a row-major sequence of typed scalar values, with exactly one row per base tick starting at zero. Integer and boolean fields of 8 or 16 bits use two bytes (two's complement when signed), 32-bit integer fields four bytes and float32 fields four IEEE 754 binary32 bytes. The C runtime rejects integer values outside the range of the field. The C runtime streams rows, derives time from the tick index, applies the requested inputs, dispatches runnables and evaluates expected values. Missing, truncated or malformed data fails replay. Memory used for replay data is proportional to the number of fields, independently of scenario length. The binary layout is an internal build artifact.

## Assumptions

For composition projects the runner lists, per scenario, what was not set: unconnected inputs and operations, external inputs without a `set.` column (held at their initial value), default responses whose columns are missing and inter-runnable variables that are read and never written. An aggregate input is listed once when no leaf is set, otherwise by missing leaf. Lines follow manifest order: signals, services, inter-runnable variables. The list is printed before the replay (before the whole CTest run on CMake) and stored as one `assumption` property per line in the JUnit testcase. It never changes a verdict. Legacy manifests do not distinguish inputs from internal cells and list nothing. The data is part of the generation metadata; a work directory without it still replays and lists nothing.

## Regression workflow

The default CLI performs generation, validation, build and replay in a temporary directory. Each individual stage (`--stage generate`, `--stage build`, `--stage replay`) requires a `--work-dir` initialized by generation. The directory retains generated sources, native executables and generation/build metadata. The build stage requires generated sources but no scenario data. Replay validates scenarios and uses the retained executable without compiling. A changed input or generated artifact requires regeneration; a changed executable or missing build requires a successful build. The workspace is exclusive to one invocation at a time.

`--cflag` and `--ldflag` repeat for extra compiler and linker arguments, such as `--cflag=-DTEST_MODE=1`. CMake is taken from PATH; on Windows the fallback is the copy shipped with the latest Visual Studio or Build Tools reported by `vswhere`. CTest comes from the same folder. A missing CMake fails before any native step; `--stage generate` and `--backend gcc` do not need it. CMake uses MSVC on the primary Windows setup. `--backend gcc` selects the direct compiler backend, with GCC as its default compiler; `--compiler` selects another compiler. Generation records these settings and replay validates input fingerprints against the retained build.

`--cache-dir` enables optional cross-invocation binary caching. The key includes the original manifest and selected ARXML files, native source and header contents, explicit comparison policy, generated code, compiler executable identity, effective CMake compiler configuration, relevant toolchain environment and compile/link arguments. Project-local headers, literal quoted includes and headers in explicitly supplied absolute include directories are fingerprinted. Keep other application headers within these inputs. A project with `root`, `codegen` or `includes` instead fingerprints exactly what it uses, also outside the project folder: the ARXML files, the component ARXML of the searched codegen folders, the sources and every header reached from them. Its build and replay stages import the project again to find that set. The CMake backend configures to establish the selected compiler before checking the cache; a cache hit skips the application build. Cached binaries have a content digest and corrupt entries are rebuilt. Scenario data and length do not affect the build key. The base command uses a fresh build when no cache is configured.

`--batch FILE` accepts a JSON array of scenario paths. Each path is relative to the batch file directory or absolute. Explicit repeated `--scenario` paths run first, followed by each batch list in CLI order. All scenarios are validated before an application build and each is executed in its own process.

### Comparison policy and JUnit

`--quiet` passes the same argument to the native program, which then prints only the failing line, `FAIL` or `PASS`; the assumption list is still printed. Verdicts and exit codes are unchanged. Quiet replay starts the executable directly on both backends, numbers the lines of a batch as CTest does, and writes the JUnit structure of the direct backend. A work directory of an earlier version has to be regenerated for it. A scenario without any `expect.` column is rejected.

`ctest -V` holds the whole output of a test in memory: about 1.2 GB for the 540 MB trace of 50 SWCs over 30,000 ticks, and it crashed once at that size. When the datasets of a CMake replay exceed 4 MiB, the executable is started directly and its lines are streamed with the same `N: ` numbers, without the CTest header and summary. The JUnit report then keeps the last 1000 lines of each trace, which include any failure, and says how many were omitted.

Exact comparison is the default. An optional `--policy FILE` JSON object maps expected column names to explicit policies, for example:

```json
{
  "expect.result": {"mode": "absolute", "tolerance": 2},
  "expect.internal": {"mode": "exact"}
}
```

Absolute comparison succeeds when the scalar difference is at most the specified nonnegative tolerance. Integer fields require an integral tolerance from 0 to the span of their type; float32 fields accept a finite decimal tolerance. Status, call counts and boolean expectations require exact matching. Missing values, nonfinite floating outputs and unavailable call observations always fail. Policies are part of generation and the cache key.

`--junit FILE` writes XML results with one testcase per replay and the scenario path property. On CMake the report uses CTest's JUnit option (CMake 3.21 or later for reporting); the direct backend writes the same testcase/failure structure. Validation or build errors produce an error result. A failing scenario leaves the batch exit status nonzero.

### BLF scenario adapter

The optional `python-can` package supplies BLF decoding. Use a JSON scenario descriptor to associate raw CAN payload fields with existing replay columns. For example, a single frame can contain the four demo columns:

```json
{
  "blf": "synthetic.blf",
  "rows": 5,
  "columns": {
    "set.sample": {"id": 291, "start_bit": 0, "length": 16},
    "out.bias": {"id": 291, "start_bit": 16, "length": 16},
    "status.bias": {"id": 291, "start_bit": 32, "length": 8},
    "expect.result": {"id": 291, "start_bit": 40, "length": 16}
  }
}
```

`blf` is a relative or absolute BLF path. All fields are raw unsigned little-endian bit slices of length 1–16, with bit zero at the least significant bit of the first payload byte. Only unsigned columns of up to 16 bits can be mapped; signed, 32-bit and float32 columns are rejected by name. Optional `extended` and `channel` select identifier type and channel. Time is relative to the first CAN message, rounded to microseconds and assigned to consecutive base-tick intervals starting at zero. Each mapped column must occur exactly once in each of the specified `rows`; absent, duplicate, out-of-order or undersized samples fail. Frames beyond the replay window are ignored. The adapter does not perform DBC scaling or sample-and-hold.

### Optional LLVM coverage

Use a separate installed Clang toolchain with matching `llvm-profdata` and `llvm-cov` executables. On Windows Clang can use the installed MSVC/Windows SDK headers and linker. The direct backend can instrument and replay an application with:

```powershell
python sil.py --backend gcc --compiler clang --coverage --coverage-dir out/coverage
```

The native compiler uses LLVM profile instrumentation and coverage mapping. Each scenario writes its own profile. The collected reports are `coverage.profdata`, `coverage.json` (LLVM export) and `coverage.txt` (LLVM report). Missing profiles or tool failures return nonzero. Override `--llvm-profdata` or `--llvm-cov` for a portable toolchain. With separate stages enable `--coverage` during generation and provide the report directory at replay. CMake/MSVC remains the default native build without LLVM.
