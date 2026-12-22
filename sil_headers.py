"""The AUTOSAR standard headers and Rte_Type.h that a composition build provides to application code."""


def guarded(name, value=''):
    return [f'#ifndef {name.partition("(")[0]}', f'#define {name} {value}'.rstrip(), '#endif']


def header(guard, lines):
    # AUTOSAR guard names, so that a component's own copy of a header and this one exclude each other.
    return [f'#ifndef {guard}', f'#define {guard}', *lines, '#endif']


PLATFORM_TYPES = ('uint8_t uint8', 'uint16_t uint16', 'uint32_t uint32', 'uint64_t uint64', 'int8_t sint8',
                  'int16_t sint16', 'int32_t sint32', 'int64_t sint64', 'uint8_t boolean', 'float float32',
                  'double float64')
STANDARD_CONSTANTS = {'E_OK': 0, 'E_NOT_OK': 1, 'STD_HIGH': 1, 'STD_LOW': 0, 'STD_ON': 1, 'STD_OFF': 0}
RTE_STATUS = {'RTE_E_OK': 0, 'RTE_E_INVALID': 1, 'RTE_E_LOST_DATA': 64, 'RTE_E_COM_STOPPED': 128,
              'RTE_E_TIMEOUT': 129, 'RTE_E_LIMIT': 130, 'RTE_E_NO_DATA': 131, 'RTE_E_TRANSMIT_ACK': 132,
              'RTE_E_NEVER_RECEIVED': 133, 'RTE_E_UNCONNECTED': 134}
# Names with a fixed value: an enumeration constant may repeat one, but never change it.
FIXED_CONSTANTS = {**STANDARD_CONSTANTS, **RTE_STATUS, 'TRUE': 1, 'FALSE': 0}
COMPILER_MACROS = (('AUTOMATIC', ''), ('TYPEDEF', ''), ('NULL_PTR', '((void *)0)'),
                   ('FUNC(rettype, memclass)', 'rettype'),
                   ('P2VAR(ptrtype, memclass, ptrclass)', 'ptrtype*'),
                   ('P2CONST(ptrtype, memclass, ptrclass)', 'const ptrtype*'),
                   ('CONSTP2VAR(ptrtype, memclass, ptrclass)', 'ptrtype* const'),
                   ('CONSTP2CONST(ptrtype, memclass, ptrclass)', 'const ptrtype* const'),
                   ('CONST(consttype, memclass)', 'const consttype'),
                   ('VAR(vartype, memclass)', 'vartype'))

STANDARD_HEADERS = {
    'Platform_Types.h': header('PLATFORM_TYPES_H', [
        '#include <stdint.h>', *(f'typedef {declaration};' for declaration in PLATFORM_TYPES),
        *guarded('TRUE', '1'), *guarded('FALSE', '0')]),
    'Std_Types.h': header('STD_TYPES_H', [
        '#include "Compiler.h"', '#include "Platform_Types.h"', 'typedef uint8 Std_ReturnType;',
        *(line for name, value in STANDARD_CONSTANTS.items() for line in guarded(name, f'{value}u'))]),
    'Compiler.h': header('COMPILER_H', [line for name, value in COMPILER_MACROS for line in guarded(name, value)]),
}


def constant_literal(value):
    if value == -2147483648:
        return '(-2147483647 - 1)'
    if value < 0:
        return f'({value})'
    return f'{value}u' if value > 2147483647 else str(value)


def rte_type_header(declarations, constants):
    return ['#pragma once', '#include "Std_Types.h"',
            *(line for name, value in RTE_STATUS.items() for line in guarded(name, f'{value}u')),
            *declarations,
            *(line for name, value in constants for line in guarded(name, constant_literal(value)))]
