// busload-monitor: bus load per time window from a candump -L log or, on Linux, live from
// a SocketCAN interface. Every frame is re-encoded to its exact length, CRC-15 and bit
// stuffing included, so the load reflects the real payloads rather than a bound.
//
//   busload-monitor -b 500k [-d 2M] [-w 100] [-W 70] capture.log      # or - for stdin
//   busload-monitor -b 500k -d 2M -i vcan0 -t 10                      # Linux only
//   busload-monitor -b 500k --frames capture.log                      # bits per frame
//
// Output: one CSV line per full window, then summary lines starting with '#'.
// Exit status: 0, 1 if any window reached the warning threshold, 2 on errors.
#include "busload/frame_bits.hpp"

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <optional>
#include <string>
#include <string_view>

#ifdef __linux__
#include <linux/can.h>
#include <linux/can/raw.h>
#include <net/if.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>
#endif

namespace {

constexpr std::uint32_t kErrorFlag = 0x20000000U;  // CAN_ERR_FLAG in a SocketCAN identifier


struct Options {
    double nominal = 0;
    double data = 0;
    double windowS = 0.1;
    double warnPct = 70.0;
    double durationS = 0;
    std::string input = "-";
    std::string interface;
    bool frames = false;
};

struct Event {
    double timestamp = 0;
    bool error = false;
    busload::Frame frame;
};

[[noreturn]] void usage(const char* message) {
    std::fprintf(stderr,
                 "busload-monitor: %s\n"
                 "usage: busload-monitor -b RATE [-d RATE] [-w MS] [-W PCT] [--frames] [LOG|-]\n"
                 "       busload-monitor -b RATE [-d RATE] [-w MS] [-W PCT] -i IFACE [-t SECONDS]\n",
                 message);
    std::exit(2);
}

double parseRate(std::string_view text) {
    if (text.empty()) {
        usage("empty bit rate");
    }
    double factor = 1;
    const char unit = text.back();
    if (unit == 'k' || unit == 'K') {
        factor = 1e3;
        text.remove_suffix(1);
    } else if (unit == 'm' || unit == 'M') {
        factor = 1e6;
        text.remove_suffix(1);
    }
    char* end = nullptr;
    const std::string number(text);
    const double value = std::strtod(number.c_str(), &end);
    if (end == number.c_str() || *end != '\0' || value <= 0) {
        usage("bit rate must look like 500000, 500k or 2M");
    }
    return value * factor;
}

double parsePositive(const char* text, const char* what) {
    char* end = nullptr;
    const double value = std::strtod(text, &end);
    if (end == text || *end != '\0' || value <= 0) {
        usage(what);
    }
    return value;
}

Options parseOptions(int argc, char** argv) {
    Options o;
    for (int i = 1; i < argc; ++i) {
        const std::string_view arg = argv[i];
        auto value = [&]() -> const char* {
            if (i + 1 >= argc) {
                usage("option needs a value");
            }
            return argv[++i];
        };
        if (arg == "-b" || arg == "--bitrate") {
            o.nominal = parseRate(value());
        } else if (arg == "-d" || arg == "--data-bitrate") {
            o.data = parseRate(value());
        } else if (arg == "-w" || arg == "--window") {
            o.windowS = parsePositive(value(), "window must be a positive number of ms") / 1000.0;
        } else if (arg == "-W" || arg == "--warn") {
            o.warnPct = parsePositive(value(), "warning threshold must be a positive percentage");
        } else if (arg == "-i" || arg == "--interface") {
            o.interface = value();
        } else if (arg == "-t" || arg == "--duration") {
            o.durationS = parsePositive(value(), "duration must be a positive number of seconds");
        } else if (arg == "--frames") {
            o.frames = true;
        } else if (arg == "-h" || arg == "--help") {
            usage("bus load of a CAN / CAN FD capture");
        } else if (!arg.empty() && arg[0] == '-' && arg != "-") {
            usage("unknown option");
        } else {
            o.input = std::string(arg);
        }
    }
    if (o.nominal <= 0) {
        usage("the nominal bit rate (-b) is required");
    }
    if (o.data == 0) {
        o.data = o.nominal;
    } else if (o.data < o.nominal) {
        usage("data bit rate below the nominal bit rate");
    }
    return o;
}

int hexValue(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

std::optional<std::uint32_t> parseHex(std::string_view text) {
    if (text.empty() || text.size() > 8) {
        return std::nullopt;
    }
    std::uint32_t value = 0;
    for (char c : text) {
        const int digit = hexValue(c);
        if (digit < 0) {
            return std::nullopt;
        }
        value = value << 4 | static_cast<std::uint32_t>(digit);
    }
    return value;
}

bool parsePayload(std::string_view hex, std::vector<std::uint8_t>& out) {
    if (hex.size() % 2 != 0) {
        return false;
    }
    for (std::size_t i = 0; i < hex.size(); i += 2) {
        const int high = hexValue(hex[i]);
        const int low = hexValue(hex[i + 1]);
        if (high < 0 || low < 0) {
            return false;
        }
        out.push_back(static_cast<std::uint8_t>(high << 4 | low));
    }
    return true;
}

// One candump -L line: "(1702634400.123456) vcan0 123#DEADBEEF", "123##1<data>" for
// CAN FD (flags nibble: 1 BRS, 2 ESI, 4 FDF), "123#R" or "123#R5" for remote frames and
// "123#<8 bytes>_E" for a Classical CAN DLC above 8. Error frames carry CAN_ERR_FLAG. A
// trailing direction field ("R"/"T", written by python-can) is ignored.
std::optional<Event> parseLine(std::string_view line) {
    std::string_view tokens[4];
    std::size_t count = 0;
    while (!line.empty() && count < 4) {
        const auto begin = line.find_first_not_of(" \t\r\n");
        if (begin == std::string_view::npos) {
            break;
        }
        line.remove_prefix(begin);
        const auto end = std::min(line.find_first_of(" \t\r\n"), line.size());
        tokens[count++] = line.substr(0, end);
        line.remove_prefix(end);
    }
    if (count < 3 || tokens[0].size() < 3 || tokens[0].front() != '(' || tokens[0].back() != ')') {
        return std::nullopt;
    }
    Event event;
    const std::string stamp(tokens[0].substr(1, tokens[0].size() - 2));
    char* end = nullptr;
    event.timestamp = std::strtod(stamp.c_str(), &end);
    if (end == stamp.c_str() || *end != '\0') {
        return std::nullopt;
    }
    const std::string_view body = tokens[2];
    const auto hash = body.find('#');
    if (hash == std::string_view::npos) {
        return std::nullopt;
    }
    const std::string_view idText = body.substr(0, hash);
    const auto id = parseHex(idText);
    if (!id) {
        return std::nullopt;
    }
    busload::Frame& f = event.frame;
    f.extended = idText.size() > 3;
    f.id = *id & (f.extended ? 0x1FFFFFFFU : 0x7FFU);
    event.error = f.extended && (*id & kErrorFlag) != 0;
    std::string_view rest = body.substr(hash + 1);
    if (event.error) {
        return event;
    }
    if (!rest.empty() && rest.front() == '#') {
        if (rest.size() < 2 || hexValue(rest[1]) < 0) {
            return std::nullopt;
        }
        const int flags = hexValue(rest[1]);
        f.fd = true;
        f.brs = (flags & 0x1) != 0;
        f.esi = (flags & 0x2) != 0;
        if (!parsePayload(rest.substr(2), f.data)) {
            return std::nullopt;
        }
        const auto* match = std::find(busload::kFdLength.begin(), busload::kFdLength.end(), f.data.size());
        if (match == busload::kFdLength.end()) {
            return std::nullopt;
        }
        f.dlc = static_cast<std::uint8_t>(match - busload::kFdLength.begin());
        return event;
    }
    if (!rest.empty() && (rest.front() == 'R' || rest.front() == 'r')) {
        f.remote = true;
        f.dlc = rest.size() > 1 ? static_cast<std::uint8_t>(std::max(0, hexValue(rest[1]))) : 0;
        return event;
    }
    const auto underscore = rest.find('_');
    if (!parsePayload(rest.substr(0, underscore), f.data) || f.data.size() > 8) {
        return std::nullopt;
    }
    f.dlc = static_cast<std::uint8_t>(f.data.size());
    if (underscore != std::string_view::npos) {
        const int raw = rest.size() > underscore + 1 ? hexValue(rest[underscore + 1]) : -1;
        if (raw < 9 || f.data.size() != 8) {
            return std::nullopt;
        }
        f.dlc = static_cast<std::uint8_t>(raw);
    }
    return event;
}

class Meter {
public:
    explicit Meter(const Options& o) : o_(o) {
        std::printf("window_start_s,frames,busy_us,load_pct\n");
    }

    void add(const Event& e) {
        if (!started_) {
            start(e.timestamp);
        }
        advance(e.timestamp);
        if (e.error) {
            ++errorFrames_;
            return;
        }
        const double seconds = busload::exactBits(e.frame).seconds(o_.nominal, o_.data);
        busy_ += seconds;
        windowBusy_ += seconds;
        ++windowFrames_;
        ++frames_;
        last_ = e.timestamp;
    }

    void start(double t) {
        started_ = true;
        first_ = t;
        last_ = t;
        window_ = 0;
    }

    // Emit every window that ends at or before t (also used on idle buses). Windows are
    // indexed from the first timestamp, so rounding never accumulates.
    void advance(double t) {
        if (!started_) {
            return;
        }
        const auto index = static_cast<unsigned long>(std::max(0.0, (t - first_) / o_.windowS));
        while (window_ < index) {
            const double pct = 100.0 * windowBusy_ / o_.windowS;
            const double at = static_cast<double>(window_) * o_.windowS;
            std::printf("%.3f,%u,%.1f,%.2f\n", at, windowFrames_, windowBusy_ * 1e6, pct);
            std::fflush(stdout);
            if (pct > peak_) {
                peak_ = pct;
                peakAt_ = at;
            }
            fullWindows_ += 1;
            overWarn_ += pct >= o_.warnPct ? 1 : 0;
            window_ += 1;
            windowBusy_ = 0;
            windowFrames_ = 0;
        }
    }

    int finish(std::optional<double> stop = std::nullopt) {
        if (stop) {
            advance(*stop);
        }
        const double span = stop.value_or(last_) - first_;
        if (fullWindows_ == 0 && frames_ > 0) {
            peak_ = 100.0 * windowBusy_ / std::max(span, o_.windowS);
            overWarn_ = peak_ >= o_.warnPct ? 1 : 0;
        }
        std::printf("# frames %lu, error frames %lu, span %.6f s, busy %.1f us\n", frames_, errorFrames_, span,
                    busy_ * 1e6);
        std::printf("# mean load %.2f %%, peak %.2f %% (window at %.3f s), %lu of %lu windows at or above %.4g %%\n",
                    span > 0 ? 100.0 * busy_ / span : 0.0, peak_, peakAt_, overWarn_, fullWindows_, o_.warnPct);
        return overWarn_ > 0 ? 1 : 0;
    }

private:
    const Options& o_;
    bool started_ = false;
    double first_ = 0, last_ = 0, windowBusy_ = 0, busy_ = 0, peak_ = 0, peakAt_ = 0;
    unsigned windowFrames_ = 0;
    unsigned long window_ = 0, frames_ = 0, errorFrames_ = 0, fullWindows_ = 0, overWarn_ = 0;
};

int runLog(const Options& o) {
    std::ifstream file;
    if (o.input != "-") {
        file.open(o.input);
        if (!file) {
            std::fprintf(stderr, "busload-monitor: cannot open %s: %s\n", o.input.c_str(), std::strerror(errno));
            return 2;
        }
    }
    std::istream& in = o.input == "-" ? std::cin : file;
    std::optional<Meter> meter;
    if (!o.frames) {
        meter.emplace(o);
    }
    std::string line;
    unsigned long number = 0;
    double previous = -1;
    while (std::getline(in, line)) {
        ++number;
        if (line.empty()) {
            continue;
        }
        const auto event = parseLine(line);
        if (!event) {
            std::fprintf(stderr, "busload-monitor: line %lu is not candump -L: %s\n", number, line.c_str());
            return 2;
        }
        if (event->timestamp < previous) {
            std::fprintf(stderr, "busload-monitor: line %lu goes back in time\n", number);
            return 2;
        }
        previous = event->timestamp;
        try {
            if (o.frames) {
                if (!event->error) {
                    const auto bits = busload::exactBits(event->frame);
                    std::printf("%.6f %X %u %u %u\n", event->timestamp, event->frame.id, bits.nominal, bits.data,
                                bits.stuff);
                }
            } else {
                meter->add(*event);
            }
        } catch (const std::invalid_argument& error) {
            std::fprintf(stderr, "busload-monitor: line %lu: %s\n", number, error.what());
            return 2;
        }
    }
    return meter ? meter->finish() : 0;
}

#ifdef __linux__
std::atomic<bool> gStop{false};

int openSocket(const std::string& name) {
    const int s = socket(PF_CAN, SOCK_RAW, CAN_RAW);
    if (s < 0) {
        return -1;
    }
    const int on = 1;
    const can_err_mask_t errors = CAN_ERR_MASK;
    ifreq ifr{};
    std::strncpy(ifr.ifr_name, name.c_str(), IFNAMSIZ - 1);
    sockaddr_can addr{};
    addr.can_family = AF_CAN;
    if (setsockopt(s, SOL_CAN_RAW, CAN_RAW_FD_FRAMES, &on, sizeof on) < 0 ||
        setsockopt(s, SOL_CAN_RAW, CAN_RAW_ERR_FILTER, &errors, sizeof errors) < 0 ||
        setsockopt(s, SOL_SOCKET, SO_TIMESTAMP, &on, sizeof on) < 0 || ioctl(s, SIOCGIFINDEX, &ifr) < 0) {
        close(s);
        return -1;
    }
    addr.can_ifindex = ifr.ifr_ifindex;
    if (bind(s, reinterpret_cast<sockaddr*>(&addr), sizeof addr) < 0) {
        close(s);
        return -1;
    }
    return s;
}

double now() {
    timeval tv{};
    gettimeofday(&tv, nullptr);
    return static_cast<double>(tv.tv_sec) + static_cast<double>(tv.tv_usec) / 1e6;
}

int runLive(const Options& o) {
    const int s = openSocket(o.interface);
    if (s < 0) {
        std::fprintf(stderr, "busload-monitor: %s: %s\n", o.interface.c_str(), std::strerror(errno));
        return 2;
    }
    std::signal(SIGINT, [](int) { gStop = true; });
    std::signal(SIGTERM, [](int) { gStop = true; });
    Meter meter(o);
    const double begin = now();
    meter.start(begin);
    canfd_frame raw{};
    char control[CMSG_SPACE(sizeof(timeval))];
    const auto observationEnd = [&]() {
        const double current = now();
        return o.durationS > 0 ? std::min(current, begin + o.durationS) : current;
    };
    while (!gStop && (o.durationS <= 0 || now() - begin < o.durationS)) {
        pollfd pfd{s, POLLIN, 0};
        if (poll(&pfd, 1, 50) <= 0) {
            meter.advance(observationEnd());
            continue;
        }
        iovec iov{&raw, sizeof raw};
        msghdr msg{};
        msg.msg_iov = &iov;
        msg.msg_iovlen = 1;
        msg.msg_control = control;
        msg.msg_controllen = sizeof control;
        const ssize_t n = recvmsg(s, &msg, 0);
        if (n != CAN_MTU && n != CANFD_MTU) {
            continue;
        }
        Event e;
        e.timestamp = now();
        for (cmsghdr* c = CMSG_FIRSTHDR(&msg); c != nullptr; c = CMSG_NXTHDR(&msg, c)) {
            if (c->cmsg_level == SOL_SOCKET && c->cmsg_type == SO_TIMESTAMP) {
                timeval tv{};
                std::memcpy(&tv, CMSG_DATA(c), sizeof tv);
                e.timestamp = static_cast<double>(tv.tv_sec) + static_cast<double>(tv.tv_usec) / 1e6;
            }
        }
        if (o.durationS > 0 && e.timestamp >= begin + o.durationS) {
            break;
        }
        e.error = (raw.can_id & CAN_ERR_FLAG) != 0;
        busload::Frame& f = e.frame;
        f.extended = (raw.can_id & CAN_EFF_FLAG) != 0;
        f.id = raw.can_id & (f.extended ? CAN_EFF_MASK : CAN_SFF_MASK);
        f.fd = n == CANFD_MTU;
        if (f.fd) {
            f.brs = (raw.flags & CANFD_BRS) != 0;
            f.esi = (raw.flags & CANFD_ESI) != 0;
            const auto* match = std::find(busload::kFdLength.begin(), busload::kFdLength.end(), raw.len);
            f.dlc = static_cast<std::uint8_t>(match - busload::kFdLength.begin());
        } else {
            f.remote = (raw.can_id & CAN_RTR_FLAG) != 0;
            f.dlc = raw.len;
#ifdef CAN_MAX_RAW_DLC
            const auto* classic = reinterpret_cast<const can_frame*>(&raw);
            if (raw.len == CAN_MAX_DLEN && classic->len8_dlc > CAN_MAX_DLC) {
                f.dlc = classic->len8_dlc;
            }
#endif
        }
        if (!f.remote) {
            f.data.assign(raw.data, raw.data + raw.len);
        }
        meter.add(e);
    }
    // Live measurements include idle time on both sides of the traffic.
    const double stop = observationEnd();
    close(s);
    return meter.finish(stop);
}
#else
int runLive(const Options&) {
    std::fprintf(stderr, "busload-monitor: live capture needs Linux SocketCAN; pass a candump -L log instead\n");
    return 2;
}
#endif

}  // namespace

int main(int argc, char** argv) {
    const Options options = parseOptions(argc, argv);
    return options.interface.empty() ? runLog(options) : runLive(options);
}
