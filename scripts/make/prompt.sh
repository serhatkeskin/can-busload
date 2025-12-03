#!/usr/bin/env bash
# Interactive mode for `make <target>`: asks for the target's parameters on a terminal.
#
#   prompt.sh <makefile> <goal> [VAR=current-value]... [VAR@choices=a|b|c]...
#
# Prints the path of a make fragment for the Makefile to `include`. The fragment
# sets every answered variable and lists them in INTERACTIVE_SET. Without a
# terminal (agents, CI, pipes) or with MAKE_NO_PROMPT=1 the fragment is empty,
# so nothing is asked and the Makefile defaults apply.
#
# Descriptions and fixed choices come from the "## " line above the variable:
#   ## What `make test` runs [all|core|backend]
#   SCOPE ?= all
# Dynamic choices come from the Makefile as CHOICES_<VAR> ("a|b|c").
# Answers are remembered per target (in .git/make-last/ when the project is a
# git repo): the next run offers to repeat them and prints the replay command.
# Works with the bash 3.2 that ships with macOS.
set -u
makefile=$1 goal=$2
shift 2

gitdir=$(git -C "$(dirname "$makefile")" rev-parse --absolute-git-dir 2>/dev/null)
if [ -n "$gitdir" ]; then
  state="$gitdir/make-last"
else
  state="${TMPDIR:-/tmp}/make-last-$(pwd | cksum | cut -d' ' -f1)"
fi
mkdir -p "$state"
out="$state/$goal.mk"
last="$state/$goal.last"
: > "$out"

finish() { echo "$out"; exit 0; }
[ "${MAKE_NO_PROMPT:-0}" = 1 ] && finish
[ -t 0 ] || finish
{ exec 3<>/dev/tty; } 2>/dev/null || finish

if [ -t 3 ] && [ -z "${NO_COLOR:-}" ]; then
  B=$'\033[1m' D=$'\033[2m' Y=$'\033[33m' C=$'\033[36m' G=$'\033[32m' R=$'\033[0m'
else
  B= D= Y= C= G= R=
fi
say() { printf '%s\n' "$*" >&3; }
ask() { printf '%s' "$1" >&3; IFS= read -r REPLY <&3 || REPLY=q; }

names=()
for arg in "$@"; do
  case "$arg" in
    *@choices=*) printf -v "choices_${arg%%@choices=*}" '%s' "${arg#*@choices=}" ;;
    *=*) names+=("${arg%%=*}"); printf -v "cur_${arg%%=*}" '%s' "${arg#*=}" ;;
  esac
done
[ ${#names[@]} -eq 0 ] && finish

# Shell-quoted replay command for the current answers.
replay() {
  local cmd="make $goal" n v
  for n in "${names[@]}"; do
    eval "v=\${ans_$n}"
    cmd="$cmd $n=$(printf '%q' "$v")"
  done
  printf '%s' "$cmd"
}

write_fragment() {
  local n v
  for n in "${names[@]}"; do
    eval "v=\${ans_$n}"
    printf '%s := %s\n' "$n" "${v//\$/\$\$}"
  done > "$out"
  printf 'INTERACTIVE_SET := %s\n' "${names[*]}" >> "$out"
  : > "$last"
  for n in "${names[@]}"; do
    eval "v=\${ans_$n}"
    printf '%s=%s\n' "$n" "$v" >> "$last"
  done
  say ""
  say "${G}▶ next time, without questions:${R}  ${B}$(replay)${R}"
  say ""
}

cancel() {
  printf '$(error make %s: cancelled)\n' "$goal" > "$out"
  finish
}

# Previous answers for this target become the defaults.
have_last=0
if [ -s "$last" ]; then
  have_last=1
  while IFS= read -r line; do
    printf -v "last_${line%%=*}" '%s' "${line#*=}"
  done < "$last"
fi

for n in "${names[@]}"; do
  eval "v=\${last_$n-\${cur_$n}}"
  printf -v "ans_$n" '%s' "$v"
done

say ""
say "${C}${B}make $goal${R} ${D}(interactive: pass any VAR=value to skip the questions)${R}"
if [ $have_last = 1 ]; then
  say "  last time: ${B}$(replay)${R}"
  ask "  ${Y}Enter${R} run it again · ${Y}e${R} edit · ${Y}q${R} quit > "
  case "$REPLY" in
    q | Q) cancel ;;
    e | E) ;;
    *) write_fragment; finish ;;
  esac
fi

for n in "${names[@]}"; do
  desc=$(awk -v n="$n" '/^## /{d=substr($0,4);next} $0~"^"n"[ \t]*[?:+]?=" && d!=""{print d;exit} {d=""}' "$makefile")
  fixed=
  case "$desc" in
    *\[*\|*\]) fixed=${desc##*[}; fixed=${fixed%]}; desc=${desc% \[*} ;;
  esac
  eval "dyn=\${choices_$n-}"
  list=${fixed:-$dyn}
  opts=()
  [ -n "$list" ] && IFS='|' read -r -a opts <<< "$list"
  nopts=${#opts[@]}

  eval "def=\${ans_$n}"
  say ""
  say "  ${B}$n${R}  ${D}$desc${R}"
  i=1
  for o in ${opts[@]+"${opts[@]}"}; do
    [ -n "$o" ] || continue
    mark=" "
    [ "$o" = "$def" ] && mark="${G}●${R}"
    say "   $mark ${Y}$i)${R} $o"
    i=$((i + 1))
  done
  while :; do
    ask "  [${def}] > "
    case "$REPLY" in
      q | Q) cancel ;;
      "") REPLY=$def ;;
    esac
    if [[ "$REPLY" =~ ^[0-9]+$ ]] && [ "$REPLY" -ge 1 ] && [ "$REPLY" -le "$nopts" ]; then
      REPLY=${opts[$((REPLY - 1))]}
    fi
    if [ -n "$fixed" ] && [[ "|$fixed|" != *"|$REPLY|"* ]]; then
      say "  ${Y}pick one of: ${fixed//|/, }${R}"
      continue
    fi
    break
  done
  printf -v "ans_$n" '%s' "$REPLY"
done

write_fragment
finish
