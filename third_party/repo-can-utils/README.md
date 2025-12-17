# can-utils frame length reference

`canframelen.c` and `canframelen.h` are copied unchanged from
[linux-can/can-utils](https://github.com/linux-can/can-utils) at commit
`8425c5389c588419ffe68ff649e9ad5d4c966479`. They are used under the BSD-3-Clause
option of their `GPL-2.0-only OR BSD-3-Clause` licence (see the file headers).

They are not part of `busload`. The test harness in `tests/reference/` links them to
cross-check the exact Classical CAN frame length (CRC-15 and bit stuffing) against an
implementation that was written independently of this project. can-utils has no exact
mode for CAN FD, so FD frames are checked against the ISO rules in the test suite instead.
