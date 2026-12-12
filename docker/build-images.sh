#!/bin/sh
# Builds the three sandbox images (Python, Node, GCC for C and C++). Run from anywhere: sh docker/build-images.sh
set -e
cd "$(dirname "$0")"
docker build -f python.Dockerfile -t skillverify/python:1 .
docker build -f node.Dockerfile -t skillverify/node:1 .
docker build -f gcc.Dockerfile -t skillverify/gcc:1 .
echo
echo "Built images:"
docker images --format "{{.Repository}}:{{.Tag}}  {{.Size}}" | grep "^skillverify/"

# Optional, not part of the default build: regenerate the lists of everything installed in the images (run after a rebuild).
#   docker run --rm --network none -v "$PWD:/w:ro" skillverify/python:1 python /w/list-python-modules.py > python-import-names.txt
#   docker run --rm --network none -v "$PWD:/w:ro" -w /opt/sandbox skillverify/node:1 node /w/list-node-packages.js > node-package-names.txt
# (then put back the "# Generated file" header lines that the committed files start with; see README.md)
