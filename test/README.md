# git-relay tests

Run the suite from the repository root:

```bash
python3 -m unittest discover -s test -v
```

On Windows:

```powershell
python -m unittest discover -s test -v
```

The suite uses the Python standard library. Tests isolate configuration and state in temporary directories. The SSH unit tests use controlled streams and mocks and require no relay server. GUI tests skip when Tk is missing. The desktop smoke tests run on Windows, and package staging runs on Linux.

On Linux, run `sh script/test-relay-ssh.sh` to exercise Git over an isolated OpenSSH server bound to the loopback interface. It uses temporary keys and requires `sshd`, `ssh-keygen`, and local admin access to start the temporary server. Install Git LFS to include the LFS and sparse-checkout scenario.
