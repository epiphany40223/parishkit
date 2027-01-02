#!/bin/sh
# In the portal's container: one look a second, until every job has ended (or
# for LIMIT seconds). Only the shell's own commands but sleep, so that looking
# takes almost no memory. A line is one of:
#   C second current held oom-kills available     (bytes; available in kB)
# where "held" is what can't be dropped: the processes' own memory and /tmp.
#   P second kind pid resident peak                    (kB)
# sample.sh SECONDS WAIT-FOR-JOBS(0|1)
LIMIT=$1
WAIT=$2
G=/sys/fs/cgroup
second=0
seen=0
quiet=0
while [ "$second" -lt "$LIMIT" ]; do
    current=0 anon=0 kills=0 available=0 steps=0
    [ -r $G/memory.current ] && read -r current <$G/memory.current
    if [ -r $G/memory.stat ]; then
        while read -r name value; do
            case $name in
                anon) anon=$((anon + value)) ;;
                shmem) anon=$((anon + value)) && break ;;
            esac
        done <$G/memory.stat
    fi
    if [ -r $G/memory.events ]; then
        while read -r name value; do
            [ "$name" = oom_kill ] && kills=$value
        done <$G/memory.events
    fi
    while read -r name value _; do
        [ "$name" = MemAvailable: ] && available=$value && break
    done </proc/meminfo
    echo "C $second $current $anon $kills $available"
    for each in /proc/[0-9]*; do
        pid=${each#/proc/}
        resident=0 peak=0 kind=other parent=0
        # A process that has just ended has no files any more.
        {
            while read -r name value _; do
                case $name in
                    PPid:) parent=$value ;;
                    VmHWM:) peak=$value ;;
                    VmRSS:) resident=$value ;;
                esac
            done <"$each/status"
        } 2>/dev/null || continue
        if [ "$pid" = 1 ]; then
            kind=gunicorn
        elif [ "$parent" = 1 ]; then
            kind=portal
        elif [ "$parent" -gt 1 ] && [ "$resident" -gt 0 ]; then
            # The steps are the portal's children.
            kind=step
        fi
        case $kind in
            step)
                # Not this shell's own sleep, whose parent is this shell.
                [ "$parent" = "$$" ] && continue
                steps=$((steps + 1))
                seen=1
                ;;
            other) continue ;;
        esac
        echo "P $second $kind $pid $resident $peak"
    done
    if [ "$WAIT" = 1 ] && [ "$seen" = 1 ]; then
        if [ "$steps" = 0 ]; then quiet=$((quiet + 1)); else quiet=0; fi
        [ "$quiet" -ge 12 ] && break
    fi
    second=$((second + 1))
    sleep 1
done
echo "E $second $seen"
