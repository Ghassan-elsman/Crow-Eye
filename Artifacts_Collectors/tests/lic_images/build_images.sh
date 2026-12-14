#!/bin/sh
# The synthetic disk images the image-parse tests read.
#
#     docker run --rm --privileged -v "<this folder>:/fixtures" \
#         python:3.12-slim sh /fixtures/build_images.sh
#
# Writes synthetic-images.tar.gz beside this script: one 8 MiB disk with an
# MBR and one NTFS partition at 1 MiB, holding what make_content.py writes,
# in every format the server accepts:
#
#     disk.raw                      the disk, byte for byte
#     disk.vhd                      VHD, fixed (qemu-img)
#     disk.vhdx                     VHDX, dynamic (qemu-img)
#     disk.vmdk                     VMDK, monolithic sparse (qemu-img)
#     disk.E01, disk.E02, ...       EWF (EnCase 6), uncompressed, 1 MiB
#                                   segments, so one image is several files
#                                   (ewfacquire)
#
# The split raw image (.001, .002, ...) is cut from disk.raw by the test
# itself. Each format is written by an independent tool rather than by the
# reader under test (dissect), so a reader that agrees with itself and not
# with the format fails here. Privileged only for the FUSE mount that puts
# the files on the NTFS volume; nothing of the host is read.
#
# Rebuild only when make_content.py changes; the archive is committed and
# the suites never run this.
set -eu
HERE=$(dirname "$0")
WORK=$(mktemp -d)
apt-get update -qq
apt-get install -y -qq --no-install-recommends ntfs-3g qemu-utils ewf-tools \
    >/dev/null
python3 "$HERE/make_content.py" "$WORK/content"

PART_SECTORS=14336          # 7 MiB
truncate -s 7M "$WORK/part.img"
mkntfs -F -Q -q -s 512 -c 4096 -p 2048 -H 255 -S 63 -L IMGTEST \
    "$WORK/part.img"
mkdir -p "$WORK/mnt"
ntfs-3g "$WORK/part.img" "$WORK/mnt"
cp -r "$WORK/content/." "$WORK/mnt/"
umount "$WORK/mnt"

python3 - "$WORK/disk.raw" "$PART_SECTORS" <<'EOF'
import struct, sys
path, sectors = sys.argv[1], int(sys.argv[2])
mbr = bytearray(512)
struct.pack_into("<I", mbr, 440, 0x1A2B3C4D)          # disk signature
entry = struct.pack("<B3sB3sII", 0x80, b"\xfe\xff\xff", 0x07,
                    b"\xfe\xff\xff", 2048, sectors)
mbr[446:462] = entry
mbr[510:512] = b"\x55\xaa"
with open(path, "wb") as handle:
    handle.write(mbr)
    handle.write(b"\0" * (2048 * 512 - 512))
EOF
cat "$WORK/part.img" >> "$WORK/disk.raw"
truncate -s 8M "$WORK/disk.raw"

OUT="$WORK/out"
mkdir -p "$OUT"
cp "$WORK/disk.raw" "$OUT/disk.raw"
qemu-img convert -f raw -O vpc -o subformat=fixed "$WORK/disk.raw" \
    "$OUT/disk.vhd"
qemu-img convert -f raw -O vhdx "$WORK/disk.raw" "$OUT/disk.vhdx"
qemu-img convert -f raw -O vmdk "$WORK/disk.raw" "$OUT/disk.vmdk"
ewfacquire -u -q -t "$OUT/disk" -f encase6 -c deflate:none -S 1MiB \
    -C SYNTH-1 -D "synthetic test image" -e tests -E 1 -N none \
    "$WORK/disk.raw" >/dev/null
tar -C "$OUT" -czf "$HERE/synthetic-images.tar.gz" .
ls -l "$OUT" "$HERE/synthetic-images.tar.gz"
rm -rf "$WORK"
