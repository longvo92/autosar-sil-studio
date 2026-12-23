"""The C code of a debug build, which stops in a debugger at a chosen RTE access.

The application sources stay as they are. The generated component headers check every RTE access, so the program
stops in the frame of the runnable, at the statement that contains the access.
"""
import re


# The file below debug/ in the work directory that VS Code opens.
WORKSPACE = 'asw-sil-debug.code-workspace'
STOP_VARIABLE = 'ASW_SIL_DEBUG_STOP'
LOCATE_VARIABLE = 'ASW_SIL_DEBUG_LOCATE'
PROTOTYPE = 'int sil_debug_access(unsigned component, unsigned target);'
RUNTIME = f'''
#ifndef _MSC_VER
#error "A debug build needs MSVC"
#endif
__declspec(dllimport) int __stdcall IsDebuggerPresent(void);
{PROTOTYPE}
static uint32_t sil_debug_time, sil_debug_stop, sil_debug_last;
static unsigned sil_debug_event, sil_debug_target, sil_debug_component, sil_debug_runnable;
static int sil_debug_active, sil_debug_locate, sil_debug_found;

/* Whether the program stops at this RTE access of the application. */
int sil_debug_access(unsigned component, unsigned target)
{{
    if (!sil_debug_active || sil_debug_time > sil_debug_stop) return 0;
    if (sil_debug_target ? target != sil_debug_target
                         : component != sil_debug_component || sil_debug_event != sil_debug_runnable) return 0;
    if (sil_debug_locate) {{
        sil_debug_last = sil_debug_time;
        sil_debug_found = 1;
        return 0;
    }}
    if (sil_debug_time != sil_debug_stop || !IsDebuggerPresent()) return 0;
    /* A runnable stops at its first access only, a target at each of its writes in this tick. */
    if (!sil_debug_target) sil_debug_active = 0;
    return 1;
}}

static void sil_debug_report(void)
{{
    if (sil_debug_found) printf("\\nASW_SIL_DEBUG_LAST %lu\\n", (unsigned long)sil_debug_last);
    else puts("\\nASW_SIL_DEBUG_LAST none");
}}

static void sil_debug_begin_tick(uint32_t time_ms)
{{
    static int ready;
    if (!ready) {{
        const char *stop = getenv("{STOP_VARIABLE}");
        unsigned long time = 0;
        ready = 1;
        sil_debug_active = stop && sscanf(stop, "%u %u %u %lu", &sil_debug_target, &sil_debug_component,
                                          &sil_debug_runnable, &time) == 4;
        sil_debug_stop = (uint32_t)time;
        sil_debug_locate = getenv("{LOCATE_VARIABLE}") != NULL;
        if (sil_debug_active && sil_debug_locate) atexit(sil_debug_report);
    }}
    sil_debug_time = time_ms;
}}
'''


def instrument(headers, accesses):
    """Let the component headers check the RTE accesses; accesses maps a symbol to (component, target) numbers."""
    for lines in headers:
        for position, line in enumerate(lines):
            match = re.fullmatch(r'#define (\w+) (\w+)', line)
            if match and match[2] in accesses:
                component, target = accesses[match[2]]
                lines[position] = (f'#define {match[1]}(...) (sil_debug_access({component}u, {target}u) ? '
                                   f'__debugbreak() : (void)0, {match[2]}(__VA_ARGS__))')
        lines.insert(2, PROTOTYPE)


def debug_targets(model, accesses, symbols, irvs):
    """Number what a debug build can stop at, and enter every RTE access of a component in accesses."""
    components = {component.instance: index + 1 for index, component in enumerate(model.components)}
    targets = []

    def add(kind, name, instance, event=0):
        targets.append({'kind': kind, 'name': name, 'instance': instance, 'component': components.get(instance, 0),
                        'target': 0 if kind == 'runnable' else len(targets) + 1, 'event': event})
        return targets[-1]['target']

    def access(symbol, instance, target=0):
        accesses[symbol] = (components[instance], target)

    for signal in model.signals:
        target = add('signal', signal.name, signal.writer.instance if signal.writer else None)
        if signal.writer:
            access(symbols[signal.writer.name], signal.writer.instance, target)
        for reader in signal.readers:
            access(symbols[reader.name], reader.instance)
    for instance, name, reads, writes in irvs:
        target = add('irv', f'{instance}.{name}', instance)
        for symbol in reads:
            access(symbol, instance)
        for symbol in writes:
            access(symbol, instance, target)
    for service in model.services:
        for client in service.clients:
            access(symbols[client.name], client.instance, add('call', client.name, client.instance))
    for index, event in enumerate(model.events):
        add('runnable', f'{event.instance}.{event.name}', event.instance, index + 1)
    return targets
