// Exact on-wire length of a Classical CAN or CAN FD frame (ISO 11898-1:2015).
//
// The dynamically stuffed region runs from SOF to the end of the CRC (Classical CAN) or
// to the end of the data field (CAN FD). In CAN FD the stuff count and CRC use fixed
// stuff bits, so their values never change the length, and a dynamic stuff bit due right
// after the last data bit is replaced by the fixed stuff bit in front of the stuff count.
// BRS and the CRC delimiter straddle the bit rate switch; both count at the nominal rate.
#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <stdexcept>
#include <vector>

namespace busload {

constexpr std::array<std::uint8_t, 16> kFdLength = {0, 1, 2, 3, 4, 5, 6, 7, 8, 12, 16, 20, 24, 32, 48, 64};
constexpr unsigned kTailBits = 13;  // CRC delimiter, ACK slot, ACK delimiter, 7 EOF, 3 intermission

struct Frame {
    std::uint32_t id = 0;
    bool extended = false;
    bool fd = false;
    bool brs = false;
    bool esi = false;
    bool remote = false;
    std::uint8_t dlc = 0;  // DLC field as transmitted
    std::vector<std::uint8_t> data;
};

struct Bits {
    unsigned nominal = 0;  // bits at the nominal bit rate
    unsigned data = 0;     // bits at the data bit rate (CAN FD with BRS)
    unsigned stuff = 0;    // dynamic stuff bits, both phases

    unsigned total() const { return nominal + data; }
    double seconds(double nominalRate, double dataRate) const { return nominal / nominalRate + data / dataRate; }
};

inline std::uint16_t crc15(const std::vector<std::uint8_t>& bits) {
    std::uint16_t crc = 0;
    for (std::uint8_t bit : bits) {
        const bool feedback = (bit ^ (crc >> 14)) & 1U;
        crc = static_cast<std::uint16_t>((crc << 1) & 0x7FFF);
        if (feedback) {
            crc ^= 0x4599;
        }
    }
    return crc;
}

inline void validate(const Frame& f) {
    if (f.id > (f.extended ? 0x1FFFFFFFU : 0x7FFU)) {
        throw std::invalid_argument("identifier does not fit its format");
    }
    if (f.dlc > 15) {
        throw std::invalid_argument("DLC above 15");
    }
    if (f.fd) {
        if (f.remote || f.data.size() != kFdLength[f.dlc]) {
            throw std::invalid_argument("CAN FD length does not match its DLC");
        }
    } else if (f.brs || f.esi) {
        throw std::invalid_argument("BRS and ESI exist only in CAN FD frames");
    } else if (f.data.size() != (f.remote ? 0U : (f.dlc > 8 ? 8U : f.dlc))) {
        throw std::invalid_argument("Classical CAN length does not match its DLC");
    }
}

inline Bits exactBits(const Frame& f) {
    validate(f);
    std::vector<std::uint8_t> bits;
    bits.reserve(64 + 8 * f.data.size());
    auto field = [&bits](std::uint32_t value, int width) {
        for (int shift = width - 1; shift >= 0; --shift) {
            bits.push_back(static_cast<std::uint8_t>((value >> shift) & 1U));
        }
    };
    bits.push_back(0);  // SOF
    if (f.extended) {
        field(f.id >> 18, 11);
        field(0b11, 2);  // SRR, IDE
        field(f.id & 0x3FFFF, 18);
    } else {
        field(f.id, 11);
    }
    std::size_t switchAt = 0;  // index of the first data-phase bit (ESI), 0 = no switch
    if (f.fd) {
        field(0, f.extended ? 1 : 2);  // RRS (+ IDE in the base format)
        field(0b10, 2);                // FDF, res
        bits.push_back(f.brs ? 1 : 0);
        if (f.brs) {
            switchAt = bits.size();
        }
        bits.push_back(f.esi ? 1 : 0);
    } else {
        field(f.remote ? 0b100 : 0b000, 3);  // RTR, IDE / r1, r0
    }
    field(f.dlc, 4);
    for (std::uint8_t byte : f.data) {
        field(byte, 8);
    }
    if (!f.fd) {
        field(crc15(bits), 15);
    }

    Bits out;
    unsigned nominalStuff = 0;
    unsigned dataStuff = 0;
    int last = -1;
    int run = 0;
    for (std::size_t i = 0; i < bits.size(); ++i) {
        run = bits[i] == last ? run + 1 : 1;
        last = bits[i];
        const bool isLast = i + 1 == bits.size();
        if (run == 5 && !(f.fd && isLast)) {
            // A stuff bit is sent at the rate of the bit that follows it.
            (switchAt != 0 && i + 1 >= switchAt ? dataStuff : nominalStuff) += 1;
            last = 1 - last;
            run = 1;
        }
    }

    const unsigned region = static_cast<unsigned>(bits.size());
    const unsigned nominalRegion = switchAt != 0 ? static_cast<unsigned>(switchAt) : region;
    unsigned fixedCrcField = 0;
    if (f.fd) {
        const unsigned crcBits = f.data.size() <= 16 ? 17 : 21;
        fixedCrcField = 4 + crcBits + (crcBits == 17 ? 6 : 7);  // stuff count, CRC, fixed stuff bits
    }
    out.stuff = nominalStuff + dataStuff;
    if (switchAt != 0) {
        out.nominal = nominalRegion + nominalStuff + kTailBits;
        out.data = region - nominalRegion + dataStuff + fixedCrcField;
    } else {
        out.nominal = region + out.stuff + fixedCrcField + kTailBits;
    }
    return out;
}

}  // namespace busload
