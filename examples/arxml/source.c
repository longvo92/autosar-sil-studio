#include "Rte.h"

static Small seed;

void Init(void)
{
    seed = 1;
}

void Step(void)
{
    Packet packet;
    Rte_Read_In_Data(&packet);
    packet.readings[0] = (WordAlias)(packet.readings[0] + seed);
    Rte_Write_Link_Data(&packet);
}

Std_ReturnType Adjust(const Packet *sample, Pair *result, Small *state)
{
    if (sample->code == 255u) {
        return E_NOT_OK;
    }
    (*result)[0] = (WordAlias)(sample->readings[0] + sample->code);
    (*result)[1] = (WordAlias)(sample->readings[1] + sample->code);
    *state = (Small)(*state + seed);
    return E_OK;
}
