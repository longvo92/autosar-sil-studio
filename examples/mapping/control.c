#include "Rte.h"

/* A synthetic component: it limits the speed and allows no drive while a plug is detected. */
void Control_Step(void)
{
    uint16 speed, limit = 0;
    uint8 gear;
    boolean enable, plugged = 1;
    Rte_Read_RP_Vehicle_Speed(&speed);
    Rte_Read_RP_Vehicle_Gear(&gear);
    Rte_Read_RP_Vehicle_Enable(&enable);
    (void)Rte_Call_RP_Nv_ReadLimit(&limit);
    /* On an error the value of the last line stays: a plug is assumed. */
    if (Rte_Call_RP_IoHwAb_DIO_Get(&plugged) != E_OK) {
        (void)Rte_Call_RP_Dem_SetEventStatus(1u);
    }
    Rte_Write_PP_Control_SpeedLimit((uint16)((plugged || !enable || gear == 0u) ? 0u : speed < limit ? speed : limit));
}
