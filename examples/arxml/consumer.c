#include "Rte.h"

void Step(void)
{
    Packet packet;
    Pair local = {111, 112}, remote = {21, 22};
    Small local_state = 5, remote_state = 6;
    Rte_Read_Link_Data(&packet);
    Std_ReturnType local_status = Rte_Call_Local_Adjust(&packet, &local, &local_state);
    Std_ReturnType remote_status = Rte_Call_Remote_Adjust(&packet, &remote, &remote_state);
    WordAlias result = (WordAlias)(local[0] + local[1] + local_state + remote[0] + remote[1] + remote_state + local_status + remote_status);
    Rte_Write_Result_Value(result);
}
