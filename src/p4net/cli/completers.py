"""prompt_toolkit completer for the p4net shell."""

from __future__ import annotations

from typing import TYPE_CHECKING, TypeAlias

from prompt_toolkit.completion import NestedCompleter

if TYPE_CHECKING:
    from p4net.cli.dispatcher import CommandDispatcher

_TopicTree: TypeAlias = dict[str, "_TopicTree"]


def build_network_completer(dispatcher: CommandDispatcher) -> NestedCompleter:
    """Build a NestedCompleter that knows about commands, hosts, and switches."""
    nested: dict[str, NestedCompleter | dict[str, None] | None] = {}
    for cmd in dispatcher.command_names:
        nested[cmd] = None
    # `topology` has one sub-verb so far: `graph`.
    if "topology" in nested:
        nested["topology"] = {"graph": None}
    # Host commands: <host> [ping|ping6|cmd|ifconfig|xterm]
    host_subs = _host_subcommands_for(dispatcher)
    for name in dispatcher.host_names:
        nested[name] = dict.fromkeys(host_subs, None)
    topics = _help_topic_tree(dispatcher)
    switch_subs: _TopicTree = {verb: {} for verb in sorted(dispatcher.switch_command_names)}
    if "table" in switch_subs:
        switch_subs["table"] = topics["<switch>"]["table"]
    switch_completer = NestedCompleter.from_nested_dict(switch_subs)
    for name in dispatcher.switch_names:
        nested[name] = switch_completer
    for name in [*dispatcher.host_names, *dispatcher.switch_names]:
        prefix = dispatcher._node_help_prefix(name)
        if prefix is not None and prefix in topics:
            topics.setdefault(name, topics[prefix])
    nested["help"] = NestedCompleter.from_nested_dict(topics)
    return NestedCompleter.from_nested_dict(nested)


def _help_topic_tree(dispatcher: CommandDispatcher) -> _TopicTree:
    topics: _TopicTree = {}
    for topic in dispatcher._available_help_topics():
        branch = topics
        for word in topic.split():
            branch = branch.setdefault(word, {})
    return topics


def _host_subcommands_for(dispatcher: CommandDispatcher) -> list[str]:
    """Same idea for host verbs."""
    handlers = getattr(dispatcher, "_host_handlers", {})
    return sorted(handlers.keys())
