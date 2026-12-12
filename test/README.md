# git-relay tests

Run the suite from the repository root:

```bash
python3 -m unittest discover -s test -v
```

On Windows:

```powershell
python -m unittest discover -s test -v
```

The suite uses the Python standard library. Tests isolate configuration and state in temporary directories. The SSH operation tests use controlled streams and mocks, so they require neither credentials nor a relay server. GUI tests skip when Tk is missing. The desktop smoke test runs on Windows, and package staging runs on Linux.
