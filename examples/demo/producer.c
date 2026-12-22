#include "Rte.h"

void Produce(void)
{
    uint16 input = 0;
    Rte_Read_Input_Value(&input);
    Rte_Write_Link_Value((uint16)(input * 2u));
}
