# Upstream DESC reference reader

The two inputs and the three files in the desc directory are distributed from PlasmaControl/DESC, v0.17.4, at commit `3c39221323e16fb19c9f843067c3a170628ad517`. They retain their upstream MIT license. We thank the DESC team for making their parser and test cases available. [Upstream tag](https://github.com/PlasmaControl/DESC/tree/v0.17.4)

The source files and test inputs were exported with Git archive from the tag. Versioneer export substitution records the tag and upstream revision in `desc/_version.py`. The release verifies the three module hashes before importing the reader and verifies the selected test input before parsing it. The parser bridge runs in an isolated child interpreter and its supported entry point reads only the two specified native input files. Numeric validation of an equilibrium is a separate operation.
