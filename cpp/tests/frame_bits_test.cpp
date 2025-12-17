// Unit tests for frame_bits.hpp. The Classical CAN golden lengths were produced by
// can-utils' canframelen.c in exact mode (third_party/repo-can-utils), an implementation
// written independently of this one.
#include "busload/frame_bits.hpp"

#include <cstdint>
#include <cstdio>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

int failures = 0;

#define CHECK(condition)                                                                 \
    do {                                                                                 \
        if (!(condition)) {                                                              \
            std::fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, #condition); \
            ++failures;                                                                  \
        }                                                                                \
    } while (0)

std::vector<std::uint8_t> bytes(const std::string& hex) {
    std::vector<std::uint8_t> out;
    for (std::size_t i = 0; i + 1 < hex.size(); i += 2) {
        out.push_back(static_cast<std::uint8_t>(std::stoul(hex.substr(i, 2), nullptr, 16)));
    }
    return out;
}

busload::Frame classic(std::uint32_t id, bool extended, const std::string& hex) {
    busload::Frame f;
    f.id = id;
    f.extended = extended;
    f.data = bytes(hex);
    f.dlc = static_cast<std::uint8_t>(f.data.size());
    return f;
}

busload::Frame fd(std::uint32_t id, bool extended, std::size_t length, std::uint8_t fill, bool brs = true) {
    busload::Frame f;
    f.id = id;
    f.extended = extended;
    f.fd = true;
    f.brs = brs;
    f.data.assign(length, fill);
    for (std::uint8_t dlc = 0; dlc < 16; ++dlc) {
        if (busload::kFdLength[dlc] == length) {
            f.dlc = dlc;
        }
    }
    return f;
}

void crcCheckValue() {
    std::vector<std::uint8_t> bits;
    for (char c : std::string("123456789")) {
        for (int shift = 7; shift >= 0; --shift) {
            bits.push_back(static_cast<std::uint8_t>((static_cast<unsigned>(c) >> shift) & 1U));
        }
    }
    CHECK(busload::crc15(bits) == 0x059E);  // CRC-15/CAN catalogue check value
}

void classicalMatchesCanUtils() {
    struct Golden {
        std::uint32_t id;
        bool extended;
        const char* payload;
        unsigned bits;
    };
    const Golden golden[] = {
        {0x123, false, "0000000000000000", 125}, {0x7FF, false, "FFFFFFFFFFFFFFFF", 126},
        {0x000, false, "", 53},                  {0x555, false, "AA55", 64},
        {0x18DAF110, true, "0210030000000000", 144}, {0x1FFFFFFF, true, "FFFFFFFFFFFFFFFF", 149},
        {0x00000000, true, "0000000000000000", 150}, {0x0C4, false, "1F8B00FF7E5A0300", 119},
    };
    for (const auto& g : golden) {
        const auto bits = busload::exactBits(classic(g.id, g.extended, g.payload));
        CHECK(bits.total() == g.bits);
        CHECK(bits.data == 0);
    }
}

void classicalWithinDavisBound() {
    // Davis et al. (2007): 47 + 8n + floor((33 + 8n) / 4) base, 67 + 8n + floor((53 + 8n) / 4) extended.
    std::uint32_t seed = 12345;
    for (int i = 0; i < 20000; ++i) {
        seed = seed * 1664525U + 1013904223U;
        const bool extended = (seed >> 31) != 0;
        const unsigned length = (seed >> 8) % 9;
        busload::Frame f;
        f.extended = extended;
        f.id = extended ? seed & 0x1FFFFFFF : (seed >> 4) & 0x7FF;
        f.dlc = static_cast<std::uint8_t>(length);
        for (unsigned b = 0; b < length; ++b) {
            seed = seed * 1664525U + 1013904223U;
            f.data.push_back(static_cast<std::uint8_t>(seed >> 24));
        }
        const unsigned header = extended ? 67 : 47;
        const unsigned stuffable = (extended ? 54 : 34) + 8 * length;
        const unsigned total = busload::exactBits(f).total();
        CHECK(total >= header + 8 * length);
        CHECK(total <= header + 8 * length + (stuffable - 1) / 4);
    }
}

void fdLayout() {
    // 0x2AA = 01010101010: no stuffing in the arbitration field, so all stuff bits of an
    // all-0x55 payload are zero and the frame has the unstuffed ISO length.
    const auto plain = busload::exactBits(fd(0x2AA, false, 64, 0x55));
    CHECK(plain.stuff == 0);
    CHECK(plain.nominal == 17 + busload::kTailBits);         // SOF..BRS, CRC delimiter..IFS
    CHECK(plain.data == 1 + 4 + 512 + 4 + 21 + 7);           // ESI, DLC, data, SBC, CRC-21, fixed stuff
    const auto small = busload::exactBits(fd(0x2AA, false, 16, 0x55));
    CHECK(small.data == 1 + 4 + 128 + 4 + 17 + 6);           // 16 bytes still use CRC-17
    const auto noBrs = busload::exactBits(fd(0x2AA, false, 64, 0x55, false));
    CHECK(noBrs.data == 0);
    CHECK(noBrs.nominal == plain.nominal + plain.data);
    // Extended: base 0x2AA and extension 0x15555 alternate too; 36 bits before ESI.
    const auto ext = busload::exactBits(fd(0x0AA95555, true, 8, 0x55));
    CHECK(ext.stuff == 0);
    CHECK(ext.nominal == 36 + busload::kTailBits);
    CHECK(ext.data == 1 + 4 + 64 + 4 + 17 + 6);
}

void fdNoDynamicStuffBeforeStuffCount() {
    // Payload 0x1F ends in five recessive bits. Classical CAN would insert a stuff bit;
    // in CAN FD the fixed stuff bit in front of the stuff count takes its place.
    CHECK(busload::exactBits(fd(0x2AA, false, 1, 0x1F)).stuff == 0);
    // Payload 0x3E has the same run one bit earlier, inside the data field: stuffed.
    CHECK(busload::exactBits(fd(0x2AA, false, 1, 0x3E)).stuff == 1);
    // A constant payload is stuffed after every fifth equal bit.
    CHECK(busload::exactBits(fd(0x2AA, false, 8, 0xFF)).stuff == 12);
}

void rejectsInconsistentFrames() {
    auto bad = classic(0x123, false, "0011");
    bad.dlc = 3;
    bool threw = false;
    try {
        busload::exactBits(bad);
    } catch (const std::invalid_argument&) {
        threw = true;
    }
    CHECK(threw);
    auto wide = classic(0x800, false, "");
    threw = false;
    try {
        busload::exactBits(wide);
    } catch (const std::invalid_argument&) {
        threw = true;
    }
    CHECK(threw);
}

void durationSplitsPhases() {
    const auto bits = busload::exactBits(fd(0x2AA, false, 64, 0x55));
    const double us = bits.seconds(500e3, 2e6) * 1e6;
    CHECK(us > 334.4 && us < 334.6);  // 30 bits at 2 us + 549 bits at 0.5 us
}

}  // namespace

int main() {
    crcCheckValue();
    classicalMatchesCanUtils();
    classicalWithinDavisBound();
    fdLayout();
    fdNoDynamicStuffBeforeStuffCount();
    rejectsInconsistentFrames();
    durationSplitsPhases();
    if (failures == 0) {
        std::printf("frame_bits_test: all checks passed\n");
    }
    return failures == 0 ? 0 : 1;
}
