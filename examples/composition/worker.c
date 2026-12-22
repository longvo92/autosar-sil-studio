#include "Rte.h"

static uint16 runs;

void Step(void)
{
    uint16 sample, local = 111, local_state = 10, remote = 222, remote_state = 20;
    Rte_Read_Link_Value(&sample);
    Std_ReturnType local_status = Rte_Call_Local_Compute(sample, &local, &local_state);
    Std_ReturnType remote_status = Rte_Call_Remote_Compute(local, &remote, &remote_state);
    uint16 result = (uint16)(local + local_state + remote + remote_state + local_status + remote_status + ++runs);
    Rte_Write_Result_Value(result);
    Rte_Call_Report_Send(result);
    Rte_Call_Report_Send(sample);
}
