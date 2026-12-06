"""Platform-neutral relay engine shared by the Linux CLI and the Windows GUI.

Modules here never import from ``git_relay.linux`` or ``git_relay.win11``: the
dependency direction is always client -> common.
"""
