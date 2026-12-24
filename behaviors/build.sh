#!/bin/sh
# Fetch Pandora at the commit this was tested with, apply the path patch and build the command-line driver.
# Needs git and the .NET 10 SDK. Everything lands in ./build and ./bin.
set -eu
cd "$(dirname "$0")"
COMMIT=1f26bbc2eb3ab5222916495af164b756bb0e5775
if [ ! -d build/pandora/.git ]; then
  mkdir -p build/pandora
  cd build/pandora
  git init -q
  git remote add origin https://github.com/Monitor221hz/Pandora-Behaviour-Engine-Plus
  git fetch -q --depth 1 origin "$COMMIT"
  git checkout -q FETCH_HEAD
  git submodule update -q --init --depth 1
  git apply ../../pandora-unix-paths.patch
  cp ../../PathX.cs Pandora.API/
  cd ../..
fi
dotnet build -c Release PandoraCli.csproj
echo "Built: $(pwd)/bin/Release/net10.0/PandoraCli"
