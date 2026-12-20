# Executable build

`auditlens.pyz` is the standard-library-only Python zip application. From the repository root, run:

```sh
python dist/auditlens.pyz examples/sensors.csv examples/contract.json --json audit.json --html audit.html
```

The intentionally invalid demonstration input returns exit status 1. See the root README for the full specification.
