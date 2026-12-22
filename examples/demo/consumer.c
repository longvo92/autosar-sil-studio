#include "Rte.h"

void Consume(void)
{
    uint16 value = 0, bias = 0;
    Rte_Read_Link_Value(&value);
    if (Rte_Call_Trim_Get(&bias) == E_OK) {
        value = (uint16)(value + bias);
    }
    Rte_Write_Output_Value(value);
}
