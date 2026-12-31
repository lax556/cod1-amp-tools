#!/bin/sh
set -eu

source_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
output_dir=${1:-"$source_dir/build"}
compiler=${CC:-gcc}
mkdir -p "$output_dir"
library=$(mktemp "$output_dir/.server-extension.XXXXXX")
test_binary=$(mktemp "$output_dir/.guard-test.XXXXXX")
trap 'rm -f "$library" "$test_binary"' EXIT HUP INT TERM

"$compiler" -m32 -O2 -Wall -Wextra -Werror -fPIC -shared \
    -Wl,-z,relro,-z,now,-z,noexecstack -pthread \
    "$source_dir/cod1-query-guard.c" -o "$library" -ldl
"$compiler" -m32 -O2 -Wall -Wextra -Werror -DCOD1_GUARD_TEST -pthread \
    "$source_dir/cod1-query-guard.c" -o "$test_binary" -ldl
chmod 755 "$test_binary"
"$test_binary"
if LD_PRELOAD="$library" "$test_binary"; then
    echo 'Unexpected success loading the guard into an incompatible executable.' >&2
    exit 1
else
    test "$?" -eq 125
fi

chmod 755 "$library"
mv "$library" "$output_dir/server-extension.so"
sha256sum "$output_dir/server-extension.so"
