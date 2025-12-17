/* Prints can-utils' exact Classical CAN frame length for each input line
 * "<hex id> <extended 0|1> <hex payload or ->", one number per line. */
#include <stdio.h>
#include <string.h>

#include "canframelen.h"

int main(void) {
    char line[256];
    while (fgets(line, sizeof line, stdin)) {
        unsigned id = 0, extended = 0;
        char payload[40] = "-";
        if (sscanf(line, "%x %u %39s", &id, &extended, payload) < 2) {
            return 2;
        }
        struct canfd_frame frame;
        memset(&frame, 0, sizeof frame);
        frame.can_id = id | (extended ? CAN_EFF_FLAG : 0U);
        size_t length = strcmp(payload, "-") == 0 ? 0 : strlen(payload) / 2;
        if (length > CAN_MAX_DLEN) {
            return 2;
        }
        for (size_t i = 0; i < length; ++i) {
            sscanf(payload + 2 * i, "%2hhx", &frame.data[i]);
        }
        frame.len = (unsigned char)length;
        printf("%u\n", can_frame_length(&frame, CFL_EXACT, CAN_MTU));
    }
    return 0;
}
