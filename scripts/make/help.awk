# Renders `make help` from the Makefile's own comments:
#
#   # Title line                  first line of the Makefile, shown on top
#   ##@ Section                   section header; every section gets its own color
#   target: deps ## Text          a target and its one-line description
#   ## Text [a|b]                 the line above a variable: listed under "Variables"
#   VAR ?= value                  (make keeps spaces before an inline comment in
#                                  the value, so variable docs go on the line above)
#
#   awk -v it=" sim install " -v color=1 -f help.awk Makefile
#     it     interactive targets (marked with *)
#     color  1 for ANSI colors (the Makefile passes 1 only on a terminal without NO_COLOR)
BEGIN {
    npal = split("36 35 33 32 34 91 96 95", pal, " ")
    n = 0; nv = 0; w = 6; vw = 4; valw = 7
}
function paint(code, s) { return color ? "\033[" code "m" s "\033[0m" : s }
function trim(s) { gsub(/^[ \t]+|[ \t]+$/, "", s); return s }

NR == 1 && /^# / { title = substr($0, 3); next }
/^##@ / { sec[++n] = substr($0, 5); next }

# "## description" line, then the variable it documents
/^## / { doc = substr($0, 4); next }
doc != "" && /^[A-Za-z_][A-Za-z0-9_]*[ \t]*[?:+]?=/ {
    name = $0; sub(/[ \t]*[?:+]?=.*/, "", name)
    val = $0; sub(/^[^=]*=/, "", val)
    vn[++nv] = name; vv[nv] = trim(val); vd[nv] = doc
    if (length(name) > vw) vw = length(name)
    if (length(vv[nv]) > valw) valw = length(vv[nv])
}
{ doc = "" }

# Target: name: deps ## description
/^[A-Za-z0-9][A-Za-z0-9_-]*:([^=]|$).*## / {
    name = $0; sub(/:.*/, "", name)
    desc = $0; sub(/^[^#]*## /, "", desc)
    cnt[n]++; tn[n, cnt[n]] = name; td[n, cnt[n]] = desc
    if (length(name) + 2 > w) w = length(name) + 2
}

END {
    if (title != "") print paint("1", title)
    for (s = 0; s <= n; s++) {
        if (!cnt[s]) continue
        print ""
        print paint("1;" pal[(s - 1) % npal + 1], s ? sec[s] : "Targets")
        for (i = 1; i <= cnt[s]; i++) {
            mark = index(it, " " tn[s, i] " ") ? paint("33", "*") : " "
            pad = sprintf("%" (w - length(tn[s, i])) "s", "")
            printf "  %s%s%s %s\n", paint("1", tn[s, i]), mark, pad, td[s, i]
        }
    }
    if (nv) {
        print ""
        print paint("1;90", "Variables")
        for (i = 1; i <= nv; i++) {
            v = vv[i] == "" ? "(empty)" : vv[i]
            printf "  %-" vw "s  %s%" (valw - length(v)) "s  %s\n", vn[i], paint("2", v), "", vd[i]
        }
    }
    if (it ~ /[^ ]/) {
        print ""
        print paint("33", "*") " asks for its parameters when run with no VAR=value on a terminal."
        print "  Any VAR=value on the command line runs it without questions."
    }
}
