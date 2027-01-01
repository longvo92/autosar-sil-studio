# Technical decisions

Python generates temporary RTE headers, main.c and CMakeLists.txt. The CMake and direct GCC backends build one native executable per CLI invocation. Each scenario launches a fresh process with fresh C static storage. The core needs the standard library only; ASW SIL Studio is a separate package, `studio/`, on PySide6, pyqtgraph and numpy (see the last two sections). Log scenarios need `python-can` and `cantools`, and definitions files in Excel or YAML format need `openpyxl` or `PyYAML`. A missing package is one message with its `pip install` name, and nothing of them is imported for other runs.

## Legacy manifest contract

- sources lists distinct C files underneath the manifest directory. Use unique, simple filenames. Include the generated Rte.h. Local headers of the same name can shadow it.
- cells maps shared uint16 storage names to initial values. Bind multiple readers to the same cell to model fan-out. Explicit writes become visible immediately. Read and write return E_OK in this slice.
- services declares external getters. Each call returns the tick's status and writes its uint16 OUT argument only on success. Repeated calls in a tick share the response.
- bindings maps globally unique Rte_Read_*, Rte_Write_* or Rte_Call_* symbols to [kind, target]. Use read, write or call. The demo has no per-instance namespace or full prototype validation.
- schedule lists [void_function_name, period_ms] pairs in execution order. All tasks start at zero. Use positive integer periods. The base tick is their GCD.
- scenario is a relative CSV path. Supply contiguous rows from zero at the base tick. set.NAME writes a cell, out.NAME and status.NAME configure services, expect.NAME compares a cell. Use integer values 0 through 65535 and status 0 or 1. A run without assertion columns ends as NOT CHECKED. Log scenarios and baselines need a composition manifest, because a legacy manifest does not tell inputs from internal cells.

Inputs apply before dispatch. Checks run after all due runnables in CSV column order. A mismatch stops the current process. A batch continues through remaining scenarios and exits nonzero if any failed. Do not infer production scheduling from data dependencies alone.

## Composition manifest contract

The `components` object selects the instance-scoped manifest. See `examples/composition/project.json` for a complete independent example. All names are case-sensitive C identifiers, except qualified endpoints which have the form `instance.port.member`. Supported members are data elements or synchronous operations.

- `components` maps instance names to `sources`, optional `header` (default `Rte.h`), and optional `sr`, `cs`, `irv`, `includes` and `shared_sources` entries. Each instance has an isolated generated include directory. The header maps short RTE API names and declared runnable/server symbols to distinct generated C functions. Sources may be compiled in several instances when their other global symbols allow it. Application-local headers must not shadow generated headers. `sil_m2_` and `sil_replay_` are reserved implementation prefixes in this schema.
- `sr` maps `port.element` to `direction` (`read` or `write`), `api`, and optional implementation `type` (default uint16). `signals` maps cell names to a `readers` list, optional `writer`, and optional `initial` value (default zero). A signal without a writer is an external input and supports `set.NAME`; all signals support `expect.NAME`. One writer may feed several readers, or none for an unused output. Each declared endpoint must be connected exactly once with the correct direction and type.
- `cs` maps `port.operation` to exactly one client `api` or server C function `server`, plus an ordered `arguments` list of `[name, direction]` or `[name, direction, type]` entries. Directions are `in`, `out`, and `inout`. The default type is uint16. An IN scalar is passed by value; an IN aggregate is a pointer to const type. OUT/INOUT arguments are pointers to the corresponding type. All functions return `Std_ReturnType`. `services` maps connection names to a nonempty `clients` list and an optional `server` endpoint. All connected operation argument names, directions and types must match. Internal calls synchronously execute the server and propagate its actual return value.
- External services omit `server`. Each tick must supply `status.SERVICE` (0–255) and `out.SERVICE.ARG` values within the declared implementation type for every OUT and INOUT argument, even when idle or returning an error, unless the service has a `default`. Successful stubs assign all configured outputs; on nonzero status they preserve OUT and INOUT values. Input arguments are observed from real calls. A shared external service uses the same tick response for all its clients.
- `default` is `{"status": 0, "out": {"ARG": value}}` on a service without a server. `status` is 0–255; `out` gives every OUT and INOUT argument with the rules of a typed signal initializer and is omitted when there are none. The stub storage starts with these values and the matching columns become optional; a column overrides only its own field. Without a default a missing response stays an error. `"automatic"` in place of the object means status 0 and zero in every output; a run names each such service whose columns are missing as answered without a provider or a given response.
- A signal may give `scaling`: `{"numerator": ["-400", "1"], "denominator": "10"}` means physical = (n0 + n1 * raw) / d0, each as exact decimal text with nonzero n1 and d0. Without it raw equals physical. `"unsupported"` marks a CompuMethod that cannot be converted; only its use in a log scenario is an error. Scaling never changes generated code, CSV values or expected values.
- A service without a server may give `scaling` as an object from OUT and INOUT arguments to such a scaling, which the ARXML importer takes from their CompuMethods.
- `signals` without a writer and `services` without a server accept `"unconnected": true`. It records that a required port has no provider, is kept by `--export-manifest` and only affects the assumption list. An unconnected service may name in `offered_by` the ports of the composition with the same interface; the importer fills it in, and each run then says that a connector may be missing.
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

The `arxml` sidecar schema is illustrated in `examples/arxml/project.json`, alongside a hand-reviewed `expected_manifest.json`. `arxml` lists relative input files or folders (all `*.arxml` directly in a folder, by name), `composition` is the absolute AUTOSAR path of the root composition, `instances` maps all leaf instance names to the source group and optional header, and `schedule` supplies an explicit order for each init/timing event by leaf instance and event short name. A periodic offset can be supplied as `offset_ms`. The adapter resolves timing periods from seconds to positive integer milliseconds. Nested instance names join prototype names with `__`. Optional `initials` supplies signal initial values using the resolved signal names, and optional `responses` maps resolved service names without a server to a `default` object. Unknown names and services with a server are problems. A called operation that nothing in the composition provides, unconnected or delegated to a port of the composition, gets the `automatic` response when `responses` does not name it, because such services are the rule in real projects. The answer is made up, so every run lists it as an assumption; a value the code depends on, such as data read from NvM, belongs in `responses` or the scenario.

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

The importer also writes `scaling` for every scalar sender-receiver element from the CompuMethod found the same way. `LINEAR` with `COMPU-INTERNAL-TO-PHYS` is taken as it stands; a lone `COMPU-PHYS-TO-INTERNAL` is inverted exactly. `IDENTICAL` and `TEXTTABLE` give none. Any other category or an invalid `LINEAR` gives `"unsupported"` and does not fail the import.

When the value and the CompuMethod both name a unit, the units must be equal; there is no unit conversion. The calculation is exact rational arithmetic on the decimal text. An integer result may miss an integer by at most 1e-6 raw units, to absorb rounded factors, and must fit the resolved type. A float32 result is rounded to binary32. Ports of one signal and the sidecar are compared after conversion.

A sidecar value replaces a form that is not read: an aggregate, another value specification or application value category, or another CompuMethod category. It never hides an invalid value of an accepted form. While other problems keep connections from being checked, unsupported forms are listed only if the sidecar has no `initials`.

Implementation data types support VALUE, TYPE_REFERENCE, fixed ARRAY and STRUCTURE categories. SW base types of size 8, 16 or 32 map to `uint*` with encoding NONE and to `sint*` with encoding 2C; size 1 or 8 with encoding BOOLEAN is `boolean`, and 32/IEEE754 is `float32`. Application data type references resolve through a unique implementation mapping. 64-bit integers, other floating types, variable-size arrays, pointers, queued/implicit communication, implicit inter-runnable variables, asynchronous calls, PIM and unsupported event types fail with an ARXML file and line. Externally invoked provided C/S ports and multiple events for a runnable are outside this subset. The importer validates its supported references and connectivity; it does not perform full AUTOSAR XSD validation. `--export-manifest` exports the validated resolved JSON. Both the imported and hand-authored JSON feed the same typed composition model.

### Import diagnostics

One import reports every independent problem, checked per file, component feature, port, connector, interface member, type, runnable, event, schedule entry, initial value and connection group. A single problem keeps the `file:line: message` form. Several are listed under `N problems found during ARXML import`, each once, ordered by the project's file list and then by line. Problems that only follow from another are left out, so fixing one can reveal more: unreadable or unindexable files and broken data type maps stop the import before instantiation, connections are checked only when every port, component prototype and connector resolves, and the schedule of an instance is checked only when all of its events are understood. A manifest is produced only when nothing was found.

### Project creation

`--create-project NEW.json --root DIR` searches the root for the composition export, outside `*_autosar_rtw`, `stub`, `slprj` and `html`, and takes the folder that holds it as the only `arxml` entry, so the interfaces, types, component and timing files must be in it too. Without `--composition` it takes the only composition that no other one contains. It writes `root` (relative to the new file, absolute across drives), `arxml`, `composition`, `codegen`, `schedule` and `responses`, never replaces a file and writes none when the import or the includes of the generated code have a problem.

The proposed schedule lists init events in composition order, then periodic events. `EXECUTION-ORDER-CONSTRAINT` successor references order the events they connect, also through runnables that are not periodic; references without a component instance apply within each instance of the type. Events that no constraint connects follow, shorter periods first, then composition order. Where the constraints leave two connected events open, the same rule decides. A cycle is a problem; nested element groups are unsupported. The output marks every entry as taken from the timing ARXML or as a proposal. `responses` gets `{"status": 0}` for unconnected operations without OUT and INOUT arguments; the other operations without a server are listed. `--report FILE` writes the schedule with these reasons, the responses and the open operations as JSON. `--list-compositions --root DIR` prints the composition paths below a root, those that no other one contains first.

## Replay dataset

Repeat `--scenario` to override the manifest's default CSV with an ordered list of paths. Python validates each scenario before compiling and writes a temporary binary dataset. Generated C depends on the manifest and schedule, independently of scenario lengths, values or column order.

The private dataset layout is little-endian. A uint32 row count and uint32 column count precede one uint32 generated field ID per CSV column (excluding time_ms). The remaining data is a row-major sequence of typed scalar values, with exactly one row per base tick starting at zero. Integer and boolean fields of 8 or 16 bits use two bytes (two's complement when signed), 32-bit integer fields four bytes and float32 fields four IEEE 754 binary32 bytes. The C runtime rejects integer values outside the range of the field. The C runtime streams rows, derives time from the tick index, applies the requested inputs, dispatches runnables and evaluates expected values. Missing, truncated or malformed data fails replay. Memory used for replay data is proportional to the number of fields, independently of scenario length. The binary layout is an internal build artifact. The executable takes the dataset name and optionally `--quiet`, `--warmup MS` and `--record FILE`. Work directories of earlier versions still replay CSV and raw BLF scenarios with expected values; NOT CHECKED runs, warm-up, log scenarios and baselines ask for a regeneration.

## Assumptions

For composition projects the runner lists, per scenario, what was not set: unconnected inputs and operations, external inputs without a `set.` column (held at their initial value), default responses whose columns are missing and inter-runnable variables that are read and never written. An aggregate input is listed once when no leaf is set, otherwise by missing leaf. Lines follow manifest order: signals, services, inter-runnable variables. The list is printed before the replay (before the whole CTest run on CMake) and stored as one `assumption` property per line in the JUnit testcase. It never changes a verdict. Legacy manifests do not distinguish inputs from internal cells and list nothing. The data is part of the generation metadata; a work directory without it still replays and lists nothing.

## Regression workflow

### Verdicts

| Verdict | Exit code | When |
|---|---:|---|
| PASS | 0 | Expected values exist outside the warm-up and all match |
| UNCHANGED | 0 | Compared with a baseline without a difference and with at most one call per external operation per compared tick |
| FAIL, CHANGED, ERROR | 1 | A mismatch, a difference, or an input, build, execution or comparison error |
| NOT CHECKED | 3 | Nothing was checked or the baseline cannot establish equivalence because only the last call was recorded |

An ARXML timing event's `OFFSET` uses seconds and must resolve to whole nonnegative milliseconds. A sidecar
`offset_ms` must agree when both are present. Repeated calls do not hide observed differences. A confirmed
difference still yields CHANGED. Expected-value checks retain their own verdict.

`warmup_ms` of a log scenario, or `--warmup-ms N` for CSV and raw BLF scenarios, replays the ticks before that time without comparing expected values or a baseline there. With expected values and a baseline both results are printed and the worse one decides. A batch exits with 1 if any scenario failed, changed or could not be compared, else 3 if any was not checked. A batch that is not all PASS ends with one line per scenario.

The native program prints `NOT CHECKED` and returns 3 when it compared nothing. Python accepts that only with this last line, because `abort()` also returns 3 on Windows, and treats exit code 0 of a scenario without expected values as a failure. CTest knows only passed and failed, so the CMake backend starts the executable directly for runs with a warm-up, without expected values or with a record. JUnit reports NOT CHECKED as `skipped`, CHANGED as `failure` and a refused comparison as `error`.

### Stages

The default CLI performs generation, validation, build and replay in a temporary directory. Each individual stage (`--stage generate`, `--stage build`, `--stage replay`) requires a `--work-dir` initialized by generation. The directory retains generated sources, native executables and generation/build metadata. The build stage requires generated sources but no scenario data. Replay validates scenarios and uses the retained executable without compiling. A changed input or generated artifact requires regeneration; a changed executable or missing build requires a successful build. The workspace is exclusive to one invocation at a time.

`--cflag` and `--ldflag` repeat for extra compiler and linker arguments, such as `--cflag=-DTEST_MODE=1`. CMake is taken from PATH; on Windows the fallback is the copy shipped with the latest Visual Studio or Build Tools reported by `vswhere`. CTest comes from the same folder. A missing CMake fails before any native step; `--stage generate` and `--backend gcc` do not need it. CMake uses MSVC on the primary Windows setup. `--backend gcc` selects the direct compiler backend, with GCC as its default compiler; `--compiler` selects another compiler. Generation records these settings and replay validates input fingerprints against the retained build.

`--cache-dir` enables optional cross-invocation binary caching. The key includes the original manifest and selected ARXML files, native source and header contents, explicit comparison policy, generated code, compiler executable identity, effective CMake compiler configuration, relevant toolchain environment and compile/link arguments. Project-local headers, literal quoted includes and headers in explicitly supplied absolute include directories are fingerprinted. Keep other application headers within these inputs. A project with `root`, `codegen` or `includes` instead fingerprints exactly what it uses, also outside the project folder: the ARXML files, the component ARXML of the searched codegen folders, the sources and every header reached from them. Its build and replay stages import the project again to find that set. An include through a macro (`#include CAL_H`) cannot be followed, so then every header in the folder of the sources and in the include folders counts, with what these include; a header that only `-D` names outside those folders is not noticed. The CMake backend configures to establish the selected compiler before checking the cache; a cache hit skips the application build. Cached binaries have a content digest and corrupt entries are rebuilt. Scenario data and length do not affect the build key. The base command uses a fresh build when no cache is configured.

`--batch FILE` accepts a JSON array of scenario paths. Each path is relative to the batch file directory or absolute. Explicit repeated `--scenario` paths run first, followed by each batch list in CLI order. All scenarios are validated before an application build and each is executed in its own process.

### Comparison policy and JUnit

`--describe FILE` (`sil_describe.py`) writes what a test case can name, for a person or a program without the project: every input with type, unit, physical range, resolution, texts, initial value and readers, every name that can be expected, the schedule, the rules of the format and an example that is valid for the project. `--check-test FILE` says whether a run would accept a test case, by encoding it like a run; it exits with 1 if not. Both read the project and need no compiler. The catalog holds signal names of the project, so whether it may be given to an online service is for its owner to decide.

`"draft": true` marks a test case whose expected values nobody has approved. It runs and is judged like any other, and says so among the assumptions, in the report of a suite and beside its requirement. The test case window has a check box for it. A new expected value should come from a requirement: one that was read from a run confirms the code with itself.

`--suite DIR` (`sil_suite.py`) runs every test case and scenario below a folder, in the order of their names.

- Unlike a batch, each file is read, replayed and judged on its own after the build. What is wrong with one, a program that crashes included, is the result of that test. There is no limit for the time of a test.
- No file is passed over in silence. A JSON file is a test, a known other file (project, policy, batch list) or an ERROR, so a slip such as `"step"` for `"steps"` is noticed. A CSV file that does not name `time_ms` in its first line counts as another file; one that names it elsewhere than first, for example because of other separators, is an ERROR. So is a folder that cannot be read. The report lists the other files; hidden files and folders are left out, and links to folders are listed but not followed.
- The exit code is that of a batch. `--junit` names the tests by their path below the folder.
- `--baseline` and `--save-baseline` keep one file per test at the same relative path. A test without a baseline is judged by its expected values and says so; a folder without any baseline of the suite is an error before the build.
- `--html FILE` writes one self-contained file. It holds the results as JSON as well, so `--previous FILE` needs only the report that was archived with the earlier release. It names the tests that are no longer good, good again, new, removed, or changed in their content or in the log, DBC and definitions that they use, and the source files that differ. A tolerance stands with every test that used it, also one of `--policy`. These differences do not change the exit code.
- If the program cannot be built, the report says so and no test in it is good.

`--save-results DIR` writes the values of every test of a suite as a numbered result file to an empty folder, and `tests.jsonl` with one line per finished test: its verdict, its result file, the signals that differ and the files that decided it. A program that crashed has no complete record, so its test has a verdict and no values. `--test NAME` runs only that test; it cannot be combined with `--html` or `--junit`, because a report covers the whole suite.

The Studio (`studio/suite.py`) shows a suite with these two options and judges nothing itself.

- The list has a line per folder, test and differing signal. A test that is picked is shown like a single run, so Next difference, Debug here and the test case window work for it.
- Run not good repeats what did not pass, did not run or is outdated. The results of the other tests stay.
- A result whose project, source, test, log, DBC, definitions or baseline changed, or that was made with other run settings, is outdated and does not count as good.
- A single run with F5 replaces the result of its test in the list. The report can be saved only after a complete run of all tests, because it would otherwise mix runs.
- Baselines of a suite repeat its subfolders, also those that the Studio saves or compares with for one test.
- Results are kept while the window is open. The folder is remembered with the project.

`--quiet` passes the same argument to the native program, which then prints only the failing line, `FAIL`, `PASS` or `NOT CHECKED`; the assumption list is still printed. Verdicts and exit codes are unchanged. Quiet replay starts the executable directly on both backends, numbers the lines of a batch as CTest does, and writes the JUnit structure of the direct backend. A work directory of an earlier version has to be regenerated for it. A scenario without any `expect.` column runs as NOT CHECKED on the command line; the library helper `generate()` still rejects it.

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

The raw adapter above stays unchanged. Scaled and sample-and-hold replay of real logs uses a log scenario.

## Log scenarios

A JSON scenario with the key `log`:

```json
{
  "log": "drive.blf",
  "dbc": ["vehicle.dbc", {"file": "chassis.dbc", "channel": 2}],
  "signals": "signals.xlsx",
  "start_ms": 0,
  "duration_ms": 60000,
  "warmup_ms": 2000
}
```

Paths are relative to the scenario file. Channels count from 1 as CAN tools show them (python-can channel 0 is channel 1); a DBC without a channel applies to all channels, and a message that then arrives on several is listed. `start_ms`, `duration_ms` and `warmup_ms` are optional. Time 0 is the first data frame plus `start_ms`. The run has one tick per base period from 0 up to the last frame, and at most the ticks before `duration_ms`.

`signals` is a CAN Toolbox signal definitions file (XLSX, CSV, YAML, JSON or TXT), read by the vendored reader in `vendor/`. `Interface` and `Data Element` of an input row name the external input `INTERFACE_ELEMENT` of the composition: the port and data element of a root port. For an operation without a server the same name is `SERVICE_ARGUMENT` for a scalar OUT or INOUT argument and `SERVICE_return` for the returned status (0 to 255), cut into the two columns at any `_`; the row takes the place of the default response of that field in every tick, and a name that fits several of them is an error. IN and aggregate arguments cannot be mapped. `examples/mapping` shows both kinds. Every enabled input row needs a CAN signal or a constant; CAN Toolbox would use 0 instead. Output rows are listed as `logged output NAME is not judged`. `Datatype` is ignored, because the implementation type is known.

Output rows with a CAN signal are decoded like inputs (value map, then formula) into physical values with their own time stamps. They are stored in a result for display, are not resampled and are never judged. A signal that no DBC has, several candidate messages, a message without frames and values that cannot be converted are listed with the run and are not errors.

- Names of CAN signals and messages match exactly, otherwise ignoring case and other characters than letters and digits, as CAN Toolbox does. Only needed messages are decoded, with `cantools`: standard and extended identifiers, CAN FD, multiplexed, signed and float signals.
- Without `Message`, the one message with that signal that has frames in the log is used. Several such messages are an error that lists them.
- The value of an input is the CAN physical value, then the value map, then the formula. A constant takes its place. `scaling` turns it into the raw value: for integers rounded half away from zero and limited to the range of the type, which is listed with count and first time. A result that is not finite is an error.
- A tick takes the last sample at or before its time; frames before time 0 count. Before its first sample an input keeps its initial value, which is listed, as is an input without any sample. Error and remote frames are ignored; frames that are too short, have another length than the message or cannot be decoded are skipped and listed. Frames are ordered by time stamp.
- Services without a server answer with `responses` or `default` of the project, or automatically (see `responses` of ARXML projects); rows of the definitions come first. A hand-written manifest without a `default` needs rows for all fields of the service.

Problems of definitions, DBC and ports are collected and reported together. The log is read once and only the samples of needed messages are kept.

`--check-log FILE` reads the project and one log scenario like a run, without a build, and writes to FILE, which must not exist yet, how every input is set: `inputs` with `name`, `state`, `source`, `frames` and `text`, `problems` that concern no single input, `outputs` with remarks about logged outputs, and the ticks and warm-up. The exit code is 1 if a run would refuse the scenario. If the log or the definitions cannot be read at all, only `problems` is filled.

| State | Meaning |
|---|---|
| `problem` | A run stops with this message |
| `empty` | No sample in the run; the text says whether the message is missing, on another channel or not decodable |
| `unset` | An external input that the definitions do not name; it keeps its initial value |
| `remark` | Set, but with limited values, skipped frames, samples of several channels or a first sample after more than one second |
| `constant`, `ok` | Set by the definitions, or by the log |

## Test cases

A JSON scenario with the key `steps`, written by a person or a program. It needs a composition project. [examples/mapping/plug.json](../examples/mapping/plug.json) is a runnable example.

```json
{"description": "The plug forbids to drive", "requirement": "REQ-12", "duration_ms": 1000, "steps": [
  {"time_ms": 0, "set": {"RP_Vehicle_Speed": 95.5, "RP_Vehicle_Enable": true}},
  {"time_ms": 500, "set": {"out.RP_IoHwAb_DIO_Get.Level": true},
   "expect": {"PP_Control_SpeedLimit": {"equals": 0, "within_ms": 20}}}]}
```

- One file is one continuous run. An input keeps its value until a later step sets it again, and the components keep their state. The next file starts from init.
- `time_ms` is a multiple of the base tick and increases from step to step. `comment` is free text. The run ends with the last step or check, or lasts `duration_ms`.
- `set` takes external inputs by the name of their signal, and answers of services without a server as `out.SERVICE.ARGUMENT` and `status.SERVICE`. `expect` takes every name of an `expect.` column without that prefix, such as a signal, `irv.INSTANCE.NAME` or `count.INSTANCE.PORT.OPERATION`.
- Values are physical, converted exactly with the CompuMethod, or an enumeration text; a boolean is `true` or `false`. An input value that the type cannot hold is an error that names the nearest values. It is never rounded or limited.
- `{"raw": 7}` in `set`, and `"raw": true` beside the limits in `expect`, give numbers as the code holds them. That is required where an ARXML project does not record how raw and physical values relate: members of records and arrays, arguments with a scaling of their own that is not in the manifest, and unsupported CompuMethods. A plain number is refused there. A JSON project states its scalings itself, so a value without one is physical; that includes a manifest written by `--export-manifest`, which cannot carry this mark.
- An expected value is what the signal holds at the end of the tick, so it already includes the inputs of its step. A plain value means `equals`. Otherwise give `equals` with an optional `tolerance`, or `min` and `max`, and optionally one of `until_ms` (it holds in every tick up to that time) and `within_ms` (it holds in one tick at least, no later than that long after the step). A value without either is checked in the tick of its step only.
- `time_tolerance_ms` beside the limits lets the value come that much earlier or later than its step: it must hold from some tick inside that time on, without a gap, to the end of the check, which is the end of that time at least. A value that is only touched does not pass. It cannot be combined with `within_ms`, where one tick is enough. A check that ends before the next step of its signal does not judge the ticks in which that next value may already come; a check that reaches into the next step, such as a limit for the whole run, holds throughout. Times of two steps of one signal that overlap are an error.
- `"tolerances": {"SIGNAL": {"value": 0.5, "time_ms": 20}}` and `"time_tolerance_ms": 20` beside `steps` hold for checks that give none. `--tolerance SIGNAL=0.5` and `--time-tolerance-ms 20` hold where the test case gives none either; they never change the length of the run. There is no value for all signals, because their units differ. A boolean, an enumeration (as a text or as a number), `min` and `max` have no value tolerance, and a default does not apply to `within_ms`. Every tolerance that was used is listed with its origin among the assumptions in the console, JUnit and the result file.
- Limits are turned into the raw values that lie inside them, float32 limits are rounded to binary32. `--policy` does not apply to them, and neither does `--warmup-ms`. A baseline is still compared exactly.
- An input that is first set after 0 ms is held at its initial value until then, which is an assumption. An answer without a default needs a value at 0 ms.
- Every problem of a file is reported at once, with its step and signal, before the build. An unknown key is a problem too.

`--log-to-test LOG_SCENARIO --output FILE` (`sil_logtest.py`) writes the inputs of a log scenario as a test case, without a build. It reads the log like a run, so start, duration, value maps, formulas, limits and held values are those of the scenario.

- A step names an input only where its raw value differs, bit by bit, from the tick before. Nothing else is left out and there is no threshold, so the test case is as long as its log and only smaller.
- A value is written in physical units if it is read back as exactly the same raw value, otherwise as `{"raw": 7}`. Before the file is written, the test case is encoded like a run and its dataset must equal that of the log scenario byte by byte.
- Only inputs are taken. Logged outputs are not turned into expected values, because they come from another build and time base.
- A test case has no warm-up. The step in which that of the log scenario ends has a comment that says so, and the ticks before it are still replayed. A baseline of a test case compares them, that of a log scenario does not.
- What was held, limited or skipped in the log is printed once and is not in the file. An existing file is never replaced. The Studio runs the same command and opens the file.

The test case table of the Studio (`studio/case_editor.py`) is a screen of its own in the main window. A run brings the result to the front, and the open test case waits behind it with its changes and its undo history; **Test case** goes back to it at the step of the cursor. It shows one row per step and one column per chosen signal. It lets the engine read the project (`--stage generate` in a work directory of its own) and then marks a cell by the rules of a run, `sil_testcase.find_problems`, so that table and command line cannot disagree. Nothing runs by itself: with unsaved changes the shown result is OUTDATED, and every run and every baseline saves the test case first. Another scenario is shown only after the changes were saved or given up. A cell has its own notation, for example `80 ± 0.5, ± 20 ms`, `<= 80, until 490 ms`, `0, within 20 ms`, `5 .. 80` and `raw 7`; what has none is shown as JSON. Saving writes a few lines per step, keeps everything the table does not show, and never writes over a file that was changed elsewhere. Take over outputs fills the selected Expect cells from the last run, only while the file, the inputs and the code are still those of that run, at the tick in which the check is judged (the end of `within_ms` or of the time tolerance), with values that are read back as exactly the same raw value.

A test case file is JSON or CSV, told apart by its ending; `sil_casetable.py` reads both into the same object, so a run, `--check-test`, a folder of tests, the editor and the view do not know the form. `--convert-test TEST_CASE --output FILE` writes the other one without a project and never replaces a file.

- A CSV test case starts with one line per entry beside the steps (`Description`, `Requirement`, `Draft`, `Duration (ms)`, `Time tolerance (ms)`, `Tolerance of SIGNAL`, `Time tolerance of SIGNAL (ms)`), then the heading `Step,Time (ms)` with the columns `Comment`, `set SIGNAL` and `expect SIGNAL`, then a row per step in the notation of the table. An empty cell says nothing: an input keeps its value. The numbers under `Step` are not read.
- The heading tells it from a CSV scenario, which starts with `time_ms`. A file that begins with such entries and has no steps is an error in a folder of tests, not another table.
- Commas, semicolons and tabs separate, since a spreadsheet uses the separator of the system. Numbers have a decimal point, and the file is UTF-8; another encoding is an error.
- A text that a spreadsheet would calculate gets an apostrophe in front, which reading removes. Every CSV file is read back before it is written, and what would not be the same is refused. Empty texts and empty `set`, `expect` and `tolerances` are left out, and the layout of a JSON file is not kept.
- `a.json` and `a.csv` in one folder are two tests, and would share one baseline, which is refused.

View test case (`studio/case_view.py`) lists the same content in words, one line per value, with the value that an input had before and the ticks in which a check is judged. While the test case is edited, the view and the export of the Studio show the table as it is, also what is not saved.

A signal that is added to the table of the editor inserts its column; the table is not built again, so that its place, widths and selection stay.

The native program applies the inputs and records every value. Python judges the checks on that record (`sil_testcase.py`), because a check over a span of time does not fit the comparison of one tick. A run that crashes or has no complete record fails. A test case without `expect` is NOT CHECKED. The console lists up to 20 failed checks by time, and unlike a CSV scenario it does not stop at the first one.

### Excel import

`python sil.py PROJECT --import-excel CASE.xlsx --excel-profile steps-v1 --output CASE.json` uses
openpyxl 3.1.x. Choose a new .json or .csv destination. The CLI imports one workbook at a time.
Open the resulting case in Studio or pass it to `--scenario`. A successful import establishes that the
case can be encoded for that project. Only replay judges its checks.

The [synthetic workbook](../examples/composition/report-calls.xlsx) illustrates the entire profile.
The importer never guesses a layout or selects the active tab.

- Use exactly one visible worksheet named `Test case`. No merged cells, formulas, Excel error values or
  dates. The worksheet rectangle may contain at most one million cells. Hidden rows and columns are read.
- Optional metadata goes in columns A and B above the header. Use the CSV labels listed above and supply
  a value for every label. Blank rows are ignored.
- Begin the header with `Step` and `Time (ms)`, then optional `Comment` and one column per `set SIGNAL`
  or `expect SIGNAL`. Use `--describe` to get project names and required responses. The Step number is
  for display. Times must be strictly increasing whole milliseconds on the project tick grid.
- Use the CSV cell notation, for example `80 +/- 0.5` or `<= 80, until 490 ms`. Use text for exact large
  numbers beyond Excel's 15 significant digits. Numeric magnitudes of 10^15 and above are rejected.
  Blank Set cells hold the previous value. Blank Expect cells add no check at that step.
- Every named signal column must contain a value somewhere. Required service responses must be set at
  time zero. This import requires at least one expected value, even though JSON and CSV support unchecked runs.

Each profile in `sil_excel.PROFILES` returns the existing test-case object. The first profile uses
`sil_casetable.read_case` and the same `write_test_dataset` validation as `--check-test` before opening
the destination for exclusive creation. Excel is an input format only. No MIL result is implied.

## Recording and baselines

`--save-baseline DIR` writes `DIR/NAME.silbase` per scenario, NAME being the file name of the scenario without its suffix; `--baseline DIR` compares with that file. A missing or damaged file is an error before the build. Saving never replaces a file, refuses two scenarios of one name and skips a failed run.

With `--record` the native program appends after every tick all sender-receiver cells, the stub responses, count, status, inputs and successful outputs of the last call of every client operation and, last, the inter-runnable variables, in little-endian binary with zero for values that do not exist. A footer marks a complete record. After a failed expected value it keeps running without further output, so that the record covers every tick. Inter-runnable variables are recorded for result files only; they are removed before a baseline is saved or compared, because they are internal to a component and may change.

A baseline is a ZIP file with `metadata.json` (format version, tick, number of ticks, warm-up, schedule, columns with type and scaling, assumptions, creation time, SHA-256 of the scenario, log, DBC, definitions and application sources, without absolute paths) and `data.bin`.

The comparison is refused when tick, number of ticks, schedule, the set, type or scaling of the external inputs and stub responses, or any of their values in any tick differs; the first difference is named. Other input files with equal values are accepted and mentioned. After the warm-up every signal with a writer and every call of a service without a server is compared, exactly unless `--policy` gives a tolerance for `expect.NAME`. A signal or operation on one side only, or another type or scaling, is CHANGED. The report names the first tick with a difference with the values of all signals that differ in it, and per changed signal the number of ticks, the first one and the largest difference, limited to 20 lines each; `changes.json` in the work directory holds all. UNCHANGED does not prove that the behavior is correct.

### Optional LLVM coverage

Use a separate installed Clang toolchain with matching `llvm-profdata` and `llvm-cov` executables. On Windows Clang can use the installed MSVC/Windows SDK headers and linker. The direct backend can instrument and replay an application with:

```powershell
python sil.py --backend gcc --compiler clang --coverage --coverage-dir out/coverage
```

The native compiler uses LLVM profile instrumentation and coverage mapping. Each scenario writes its own profile. The collected reports are `coverage.profdata`, `coverage.json` (LLVM export) and `coverage.txt` (LLVM report). Missing profiles or tool failures return nonzero. Override `--llvm-profdata` or `--llvm-cov` for a portable toolchain. With separate stages enable `--coverage` during generation and provide the report directory at replay. CMake/MSVC remains the default native build without LLVM.

## Result file

`--save-result FILE.silrun` writes the outcome of one scenario for ASW SIL Studio; a batch is an error. It is written for PASS, FAIL, NOT CHECKED, UNCHANGED, CHANGED and a refused comparison, also after a failed expected value: the replay records to the last tick while the console output stays as without a result. An error before the replay, or a native run without a complete record, writes no file. The new file is written beside the target and then renamed over it. It needs a composition project and a work directory of this version.

The file is a ZIP with `metadata.json` and little-endian binary entries, each with its size and SHA-256 (`sil_result.py`, format 1):

- `rows`: every column after every tick, the columns of a baseline followed by the inter-runnable variables;
- per expected column its values and tolerance, and the ticks from the warm-up on that fail it, by the rule of the native program. The first of them is the failing line of the trace. A test case adds the ticks that have an expected value and the physical limits per tick; a value to be reached is due at the end of its time;
- with `--baseline` the entry of `changes.json`, the baseline values of the compared columns and the differing ticks;
- logged outputs with time stamps, and per external input and stub response the spans in which it is held for lack of samples: before the first sample, in a gap of more than three usual sample periods, or, for an input, the whole run if the scenario does not set it;
- the composition: components, writers and readers (`unread` names the connected readers whose code, with the headers it includes, never mentions the `Rte_Read` call of the element; if a macro pastes such a name together, none of that component), inter-runnable variables, services with their clients, the schedule, and units and enumeration texts from the CompuMethods and data types of an ARXML project (not part of an exported manifest);
- verdict, assumptions, messages, tick, warm-up, scenario, creation time, hashes of project, scenario, sources and log files, taken before the files are read, and the path and SHA-256 of every input file relative to the project folder.

A damaged file, a changed entry or another format version is an error, never an empty result.

## Debug sessions

`--debug NAME --debug-ms N` prepares a session for one scenario and judges nothing. `NAME` is a signal, `INSTANCE.IRV`, a client operation as in the scenario columns (`INSTANCE.PORT.OPERATION`) or `INSTANCE.RUNNABLE`; `signal:`, `irv:`, `call:` or `runnable:` in front resolves an ambiguous name. It needs a composition project, Windows, the CMake backend with MSVC, and `--work-dir`, because the debugger uses the program and its symbols later.

- **Stop without touching the source.** In a debug build the component headers define every RTE access as a macro that asks the harness first and executes `__debugbreak()` in the frame of the runnable. The stop is therefore at the statement of the access, before the value is written, and Step Over goes on in the C source. Breakpoints of VS Code cannot be preset from outside, and conditional ones would be evaluated on every tick. A normal build contains none of this and keeps its generation ID.
- **Which tick.** The program first replays once without stopping and reports the last access up to N, so a value held since an earlier tick stops where it was written. A target stops at every write in that tick, a runnable at its first RTE access; a runnable without one cannot be chosen.
- **Continue after a mismatch.** The replay is recorded to `NUL`, because a recorded replay goes on after a failed check.
- **Only under a debugger.** `ASW_SIL_DEBUG_STOP` holds the target and the time; without a debugger attached the program does not stop.
- **Files.** `debug/asw-sil-debug.code-workspace` in the work directory names the source folders, the program and its arguments. It is removed at the start of each request, so a failure cannot open an earlier session. Datasets are named after their content and an up-to-date program is not built again, because a paused program keeps both open.
- **Studio.** It uses the work directory `d` next to `w` of the runs, refuses an outdated result, and starts `Code.exe` with the workspace. VS Code has no command that starts debugging, so the user presses F5 there.

Not supported: GCC or Clang builds; components that declare an RTE API themselves or use its name without calling it, for example as a function pointer, which Embedded Coder does not do; and original names of globals that the build isolates; the debugger shows those with their prefix from `symbols.json`. At the first access of a runnable, locals that are not assigned yet hold filler values.

## ASW SIL Studio

`python -m studio [PROJECT.json]`, or the executable of `scripts/build_studio.py`. The window has no logic of its own for running, judging or comparing: it starts `sil.py` (the executable starts itself with `--cli`) as a child process with `--work-dir`, `--cache-dir`, `--save-result` and `--quiet`, and shows the result file. Stop ends the process tree. A run without a result file is an ERROR with the compiler or ARXML lines of the output. `studio/model.py`, `studio/names.py` and `studio/session.py` do not import Qt; `sil*.py` never imports `studio`.

- Work directory, build cache and settings are below `%LOCALAPPDATA%\AswSilStudio` (`ASW_SIL_STUDIO_HOME` overrides it). Visible signals, lanes, zoom, cursor, units, scenario, run settings and the baseline folder are kept per project, never in the project file.
- **Two screens for a project, the result and the test case.** Before a result the ready page says what the project is and whether it can run here. Tests stand above Signals on the left. In the middle are the curves, the system (the connections of the selected signal) or, if something differs, the path of the fault; the choice between the first two is kept. There are no layout presets, no overview and no signal watch: they showed the same values again. The inspector stays hidden until it is asked for under View. Assumptions, Log, Problems, Build log and Run history open below only when they are asked for; only a result with the verdict ERROR brings up Problems by itself, and a run without a result shows its output on the ready page.
- **The Studio looks between the components, the debugger inside them.** Inter-runnable variables are only counted in the list of changes, unless one is marked as wrong or changed. The verdict names the component in which the difference of the shown signal starts, by the rules of the fault path below: "starts in" only if everything that other components gave it was compared and matched, otherwise "first seen in", and nothing if several components may be the reason.
- **The list of changes answers one question: what differs between the tick before and this one.** It stands below every view. A value that stayed the same is not listed, also when it differs from an expected one; the verdict tells that. The lines follow the order in which the writing components ran, external inputs first. Both values are those at the end of a tick, and a call without a value counts as a change. `Run.changed` reads two rows of the record and loads no column.
- **The line of the difference shows only recorded values.** It is the second line of the verdict. A missing value or expectation is a dash and is never counted or worded as a match. It appears only for a result with marked ticks and tells the place of the difference apart from the cursor. While it shows a current FAIL or CHANGED result, the sentence of the verdict moves to the tooltip of the verdict word.
- **Regression.** The folder `tests` beside the project opens with it unless the user chose or closed a folder. Accept as baseline runs every test with `--save-baseline` into a new folder below `baselines` that gets its name when the run is complete, and the next runs compare with it. A folder of an accept run that did not end is removed, an accepted one is never written over, and tests without a baseline because they failed are named. After a run, the list offers to run all tests again when a file that all tests share has changed; this is not known for runs of an earlier session, whose tests read NOT RUN.
- **A recorded result is a copy with its SHA-256** (`studio/recorded.py`, without Qt) below the work folder of the project: the last 10 single runs, within 200 MB, and one saved session. Runs of a whole folder of tests are not recorded, and the history panel says so. Opening or restoring runs nothing, refuses a changed copy or another project, and says when the result was recorded; the files of the run are hashed again, so that an old result shows as OUTDATED.
- **Nothing of these files is silently lost.** Only an absent history list is empty. A list that cannot be read is reported and never written over; damaged entries and missing results are reported in the history and under Problems, and stay in the list. A copy has to match the SHA-256 of the result as it was read. A saved session writes a copy with a new name and then switches `session.json` in one step, so that a failed save leaves the earlier one. Restoring checks the scenario and the folder of tests before it changes anything, and a session without a result or folder leaves none on the screen.
- **A legacy manifest** has no composition that a result could describe, so Run and the runs of a folder are refused with that reason.
- **Plot only is a display mode, not a choice of comparison.** The engine compares, records and exits as before, and history, sessions, baselines and exported data keep its result. The views get a copy of the result without expected values, mismatches and baseline (`Run.without_comparison`), and PASS, UNCHANGED, FAIL and CHANGED read PLOT ONLY wherever the window presents a verdict. ERROR, NOT CHECKED, OUTDATED and problems of the build or of files stay, and the log keeps its text. No test counts as good then, so "Not good only" hides none and "Run not good" runs all of them: a failed one is never left out as good. The choice is kept per project and in a saved session; it is not "Compare with: nothing".
- **Nothing moves with the cursor but its values.** Labels, cards and columns keep the room of the longest value since the signal was selected, and a card for expected values stays, with a dash, as long as the run has any for the signal. During a drag the line follows the mouse at once and the other views at most every 40 ms; the last place is always told.
- **Playback only moves cursor A** through the loaded result. It pauses when the view, the result or the project changes.
- **Layout** is stored under keys with a version, so that an older one is ignored. Reset layout changes docks, hidden parts and the divider, nothing of a project.
- **Differences have no table of their own.** The signals that differ are the first group of the signal list; a double click goes to the first tick of one.
- **One list of tests.** It holds the tests of the chosen folder and the other scenarios of the project, each with its last result of this session. A result that no longer fits its files is marked outdated there as well. The start page shows the last verdict of a project as text with its time, not as a state, because its files are not checked again.
- **Colors** are only in `studio/theme.py`, by role, for a light look (Industrial Neutral) and a dark one (Soft Graphite) with a contrast of at least 4.5 for text. Green is for Run and for what passed, amber for warnings. Red and orange stand for differences alone: a wrong value is drawn red and a changed one orange, with the expected or baseline value as a thin dashed line of another color, only where it differs. A signal keeps one of eight other colors, chosen by its place in the run, in every lane; expected and baseline lines are dashed. A green line below a lane marks the ticks that were compared and match. Ticks that nobody compared have no line, so that they never look like a success. Curves and cursors are 1 to 4 whole pixels wide, 2 unless the user chooses another width: Qt draws a line of 1.7 pixels with one pixel or with two, depending on where it lies. Names and values of signals, axes and the log are in Cascadia Mono (or Consolas), the rest in Segoe UI; both come with Windows and are not packed with the program. Nothing is shown twice in one window: a button that has nothing to do now is hidden rather than gray, and Ctrl+K says why a command cannot run. Exported pictures are always light. A test measures the contrast of texts and icons on rendered windows in both looks, because a text of a scene does not take its color from the style.
- **Fault path** (`studio/trace.py`, without Qt) goes from a differing signal back through the components that fed it, over signals and calls. A component counts as reached by a wrong value if that value was there in an earlier tick, or in the same tick unless all of its runnables ran before the writer. An earlier wrong value of the same component counts as a possible reason too. A component is called the start only if everything that other components gave it was compared in every tick up to that value and matched, within the tolerances of the comparison; otherwise it is "first seen here", with the names of what was not compared. Components that are the reason of each other are named together. The path says where to look, not that the code there is wrong: the expected values can be wrong too.
- **A fixed value range is a choice of the user.** Fit, Fit values and the zoom box leave it alone, and it is stored with the lanes. It belongs to the shown unit, so that switching between physical and raw drops it.
- **The inspector is the only selection.** Signal list, scope, connections and differences move it, and Debug here stops at what it shows. The result file does not say which runnable wrote a signal, so only the component is named. "end of tick" and "tick before" are two samples of the record, not what a runnable read.
- **Reader order.** A note below an input names the earlier value only if every runnable of the reading component that ran in the tick ran before every runnable of the writing one; a mixed order is named as such, and so is a call in the tick to a server function of either component, whose time the schedule does not show; anything else gets no note.
- **A FAIL or CHANGED result** opens at its first difference. Next difference counts one entry per differing value, in the order of the first tick.
- **Preview lane.** A clicked signal takes one lane that the next click replaces; its check box keeps it.
- **New projects** are proposed as `Documents/ASW SIL/<composition>/project.json` (`ASW_SIL_STUDIO_DOCUMENTS` replaces the Documents folder), never inside the codegen root. One composition is taken without a question; of several the user chooses, because the list does not say which one is the top.
- **Reserved folder.** The dialog makes the project folder with an exclusive mkdir, lets the engine write a draft into it and then creates `project.json` without replacing one; it removes or rewrites only what it made itself.
- **New log scenarios** take over DBC files, definitions and warm-up of the last one of the project. They are shown before the file is written, and a missing file blocks it. Edit log scenario changes the files and times of an existing one in the same dialog and does not write over a change made outside it.
- **Check inputs** in that dialog runs `--check-log` with the entered files. It is optional and never blocks the scenario; a change of a file removes the shown table.
- **Problems of a scenario**, such as unknown columns, are a table with similar names in place of the output, which can be opened below it.
- **Assumptions** are sorted into groups by their text (`ASSUMPTION_GROUPS` in `sil_scenarios.py`), the riskiest first. A line that fits no group is listed under Other. The verdict bar counts those about inputs without data.
- **Long signal lists** start closed above 60 signals, except components with a difference. The inspector has one open section at a time.
- **Baselines** go to `baselines` next to the project unless another folder is chosen. Its direct subfolders and the folders used before are offered as well, if they hold a baseline of the scenario.
- **Open file** starts VS Code at the line of a compiler or ARXML message. Without VS Code only `.c`, `.h`, `.arxml`, `.json` and `.csv` files are handed to Windows, otherwise their folder, so that nothing is run. MSBuild writes paths in the code page of the console; a letter that is lost there matches any one, as long as a single file fits.
- A result is marked OUTDATED when an input file of it changes (checked every 1.5 s and on activation), another scenario is selected, the run settings change or a later run was stopped. New files added to a codegen or ARXML folder are not noticed until the next run.
- When git ignores generated sources of a run, the assumptions say so with the date of the newest one: a pull does not update such files, so the code stays old although the repository is new. Nothing is said without git or outside a repository.
- Lines are drawn as steps; long ranges keep the first, smallest, largest and last value of bins that are never wider than a pixel, so no peak disappears. Lines with many changes in view are drawn one pixel wide.
- A legacy manifest can be run only on the command line.

