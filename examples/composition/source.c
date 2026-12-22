#include "Rte.h"

static uint16 seed;

void Init(void)
{
    seed = 2;
}

void Step(void)
{
    uint16 input;
    Rte_Read_Input_Value(&input);
    Rte_Write_Link_Value((uint16)(input + seed));
}

Std_ReturnType Compute(uint16 sample, uint16 *result, uint16 *state)
{
    if (sample >= 10u) {
        return E_NOT_OK;
    }
    *result = (uint16)(sample * 2u);
    *state = (uint16)(*state + seed);
    return E_OK;
}
