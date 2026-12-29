#!/bin/bash
# Install Ubuntu packages in CI, trying again when a mirror lacks a version.
#
# After a package's update, some of a mirror's servers can lack the new version
# for hours, on and off, while the lists already name it, and the install
# answers 404 (#4209). Another try may reach a server that has it, and apt keeps
# what it already fetched. Each attempt runs update and install together, in
# case the lists have moved on. A real fault, such as a package that does not
# exist, fails every attempt and still fails the job. Arguments are passed to
# apt-get install.
set -uo pipefail

# A mirror that is silent is given up after 30 s, three times.
options=(-o Acquire::Retries=3 -o Acquire::http::Timeout=30)
attempts=5
pause=20

# apt-get as root, never asking a question (sudo drops the environment).
apt() {
    local run=(env DEBIAN_FRONTEND=noninteractive apt-get "${options[@]}" "$@")
    if [ "$(id -u)" = 0 ]; then "${run[@]}"; else sudo "${run[@]}"; fi
}

for attempt in $(seq 1 "$attempts"); do
    echo "ci-apt-install: attempt ${attempt}/${attempts}: apt-get install $*"
    # No APT::Update::Error-Mode=any: hosted runners list other vendors' sources too.
    if apt update && apt install -y "$@"; then
        exit 0
    fi
    if [ "$attempt" -lt "$attempts" ]; then
        echo "ci-apt-install: attempt ${attempt} failed; retrying in ${pause}s"
        sleep "$pause"
    fi
done
echo "ci-apt-install: apt-get failed after ${attempts} attempts" >&2
exit 1
