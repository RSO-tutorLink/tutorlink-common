#!/usr/bin/env sh
# Iz proto/catalog.proto generira Python stube v src/tutorlink_common/proto/.
# Zaženi iz korena repozitorija po vsaki spremembi .proto datoteke
# (potrebuje grpcio-tools iz dev skupine).
#
# "-I tutorlink_common/proto=proto" pove protoc, da je mapa proto/ v Pythonu paket
# tutorlink_common.proto, zato generirana koda uvaža "from tutorlink_common.proto import ...".
set -e
python -m grpc_tools.protoc \
  -I tutorlink_common/proto=proto \
  --python_out=src \
  --grpc_python_out=src \
  --pyi_out=src \
  proto/catalog.proto
