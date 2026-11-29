"""Console-script entry point for the `p4net` command.

Loads a topology Python file, brings up a `Network`, optionally calls
`module.setup(net)`, and either drops the user into the interactive
shell (default) or sleeps until SIGINT (`--no-shell`).
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import logging
import signal
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

from p4net.network import Network, NetworkError
from p4net.topo import Topology


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="p4net",
        description="Bring up a p4net topology and optionally drop into an interactive shell.",
    )
    p.add_argument(
        "topology_file",
        type=Path,
        help="Path to a .py file defining a module-level `topology: Topology` "
        "(and optionally a `setup(net)` function).",
    )
    p.add_argument(
        "--no-shell",
        action="store_true",
        help="Skip the interactive shell; bring up the network, run setup, "
        "block until SIGINT, then tear down.",
    )
    p.add_argument(
        "--external-controller",
        action="store_true",
        help="Start BMv2 without a pipeline and leave P4Runtime to an external controller.",
    )
    p.add_argument(
        "--unsafe",
        action="store_true",
        help="Skip Topology.validate() before bring-up.",
    )
    p.add_argument(
        "--log-dir",
        type=Path,
        default=None,
        help="Directory for BMv2 log files (default: a fresh tempdir).",
    )
    p.add_argument(
        "--pcap-dir",
        type=Path,
        default=None,
        help="Directory for per-port BMv2 pcaps (default: pcaps disabled).",
    )
    p.add_argument(
        "--extra-compile-arg",
        action="append",
        default=[],
        metavar="ARG",
        help="Extra argument to pass to p4c (repeatable).",
    )
    p.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Increase log verbosity (-v INFO, -vv DEBUG; default WARNING).",
    )
    return p


_VERBOSITY_LEVELS = {0: logging.WARNING, 1: logging.INFO}


def _configure_logging(verbosity: int) -> None:
    """Configure the root logger based on the CLI ``-v`` count."""
    level = _VERBOSITY_LEVELS.get(verbosity, logging.DEBUG)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(name)s %(levelname)s: %(message)s",
        datefmt="%H:%M:%S",
    )


def _load_topology_module(path: Path) -> ModuleType:
    """Import a Python file by path and return the module."""
    if not path.is_file():
        raise FileNotFoundError(f"topology file not found: {path}")
    name = f"_p4net_topology_{path.stem}_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"could not build module spec for {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def _resolve_topology(module: ModuleType, path: Path) -> Topology:
    topo = getattr(module, "topology", None)
    if topo is None:
        raise SystemExit(
            f"topology file {path} must define a module-level `topology` "
            "variable of type p4net.topo.Topology"
        )
    if not isinstance(topo, Topology):
        raise SystemExit(
            f"topology file {path}: `topology` must be a p4net.topo.Topology "
            f"instance, got {type(topo).__name__}"
        )
    return topo


def _wait_for_signal() -> None:
    """Block until SIGINT/SIGTERM. Used for --no-shell mode."""
    signal.pause()


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the ``p4net`` console script.

    Parses CLI arguments, loads the topology Python file, brings the
    network up, runs the optional ``setup(net)`` hook, then either
    drops into the interactive shell (default) or blocks on
    ``signal.pause()`` (``--no-shell``). Returns a process exit code.
    """
    parser = _build_parser()
    ns = parser.parse_args(argv)
    _configure_logging(ns.verbose)
    try:
        module = _load_topology_module(ns.topology_file)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (ImportError, SyntaxError) as exc:
        print(f"error: could not load {ns.topology_file}: {exc}", file=sys.stderr)
        return 2
    try:
        topology = _resolve_topology(module, ns.topology_file)
    except SystemExit as exc:
        print(f"error: {exc.code}", file=sys.stderr)
        return 2

    setup_fn = getattr(module, "setup", None)
    if setup_fn is not None and not callable(setup_fn):
        print(
            f"error: {ns.topology_file}: `setup` must be callable, got {type(setup_fn).__name__}",
            file=sys.stderr,
        )
        return 2

    network = Network(
        topology,
        log_dir=ns.log_dir,
        pcap_dir=ns.pcap_dir,
        unsafe=ns.unsafe,
        extra_compile_args=tuple(ns.extra_compile_arg),
        external_controller=ns.external_controller,
    )
    if not ns.no_shell:
        print(f"Starting {ns.topology_file.name}...", flush=True)

    try:
        with network as net:
            if setup_fn is not None:
                setup_fn(net)
            if ns.no_shell:
                with contextlib.suppress(KeyboardInterrupt):
                    _wait_for_signal()
            else:
                from p4net.cli.shell import P4NetShell

                host_count = len(net.hosts)
                switch_count = len(net.switches)
                host_label = "host" if host_count == 1 else "hosts"
                switch_label = "switch" if switch_count == 1 else "switches"
                print(
                    f"Ready ({host_count} {host_label}, {switch_count} {switch_label}). "
                    "Type 'help' for commands.\n",
                    flush=True,
                )
                with contextlib.suppress(KeyboardInterrupt):
                    P4NetShell(net).run()
                print("Stopping topology...", flush=True)
    except NetworkError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def _entry_point() -> int:
    """Wrapper used by the console script."""
    return main()


if __name__ == "__main__":
    raise SystemExit(main())


# Re-export for the entry point declared in pyproject.toml.
__all__ = ["main"]


# Keep `Any` import alive (used by future extension hooks).
_ = Any
