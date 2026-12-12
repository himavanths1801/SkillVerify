@echo off
rem Builds the three sandbox images (Python, Node, GCC for C and C++). Run from anywhere: docker\build-images.bat
cd /d "%~dp0"
docker build -f python.Dockerfile -t skillverify/python:1 . || goto :failed
docker build -f node.Dockerfile -t skillverify/node:1 . || goto :failed
docker build -f gcc.Dockerfile -t skillverify/gcc:1 . || goto :failed
echo.
echo Built images:
docker images --format "{{.Repository}}:{{.Tag}}  {{.Size}}" | findstr /b "skillverify/"
rem Optional, not part of the default build: regenerate the lists of everything installed in the images (after a rebuild).
rem   docker run --rm --network none -v "%cd%:/w:ro" skillverify/python:1 python /w/list-python-modules.py > python-import-names.txt
rem   docker run --rm --network none -v "%cd%:/w:ro" -w /opt/sandbox skillverify/node:1 node /w/list-node-packages.js > node-package-names.txt
rem   (then put back the "# Generated file" header lines that the committed files start with; see README.md)
exit /b 0
:failed
echo.
echo The build failed. Is Docker running, and are you online (the build downloads packages)?
exit /b 1
