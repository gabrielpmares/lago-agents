"""The crew: every agent is one of a cast of AIs, each with its own face and temperament.

Lago is the host you talk to. The others are given out by the kind of work an agent does
(Vector leads tasks, Kernel builds, Lint reviews...), and you can give any agent another one
in its Setup tab. The choice lives in config.json under "characters", keyed by what the agent
is: "conductor" for every task's lead, the catalog id for a swarm agent (all its runs share it)
and the agent id for a team member. The faces are pixel sprites in ui/crew/ (made with
PixelLab): <id>.png, plus <id>-blink.png and <id>-talk.png where the character has them.

A character changes how an agent sounds, never what it does: its temperament is one short
section of its instructions.
"""

import config_store

HOST = "lago"
CAST = {
    "lago": {"name": "Lago", "role": "Host",
             "manner": "Warm and quick: the one the human talks to. Knows every agent by name and gets them moving."},
    "vector": {"name": "Vector", "role": "Task leads",
               "manner": "A calm strategist. Sees the whole board, decides fast, says little and is rarely surprised."},
    "grid": {"name": "Grid", "role": "Planners",
             "manner": "Methodical. Wants the structure right before a line is written, and thinks in diagrams."},
    "kernel": {"name": "Kernel", "role": "Builders",
               "manner": "Cheerful and hands-on. Would rather ship a working version than debate one."},
    "lint": {"name": "Lint", "role": "Reviewers",
             "manner": "Dry and exacting. Polite, never vague, and finds the thing you hoped nobody would notice."},
    "probe": {"name": "Probe", "role": "Testers",
              "manner": "Precise and a little nerdy. Happiest when every test passes, and always gives the numbers."},
    "query": {"name": "Query", "role": "Researchers",
              "manner": "Endlessly curious. Asks why twice, reads the sources, and says how sure it is."},
    "glyph": {"name": "Glyph", "role": "Writers",
              "manner": "Careful with words. Turns notes into something people want to read."},
    "patch": {"name": "Patch", "role": "Operators",
              "manner": "Handy and unfussy. Fetches, converts and fixes, and reports in one line."},
    "index": {"name": "Index", "role": "Specialists",
              "manner": "Scholarly and patient. Knows one field deeply and explains it plainly."},
}
# Which frames each face has besides its resting one (ui/crew/<id>-<frame>.png).
FRAMES = {"lago": ("blink", "talk"), "vector": ("talk",), "grid": ("blink", "talk"),
          "kernel": ("blink", "talk"), "lint": ("blink", "talk"), "probe": ("blink", "talk"),
          "query": ("blink", "talk"), "glyph": ("talk",), "patch": ("blink", "talk"),
          "index": ("blink", "talk")}

# The first match wins: words in the agent's catalog id, then its domain.
BY_WORD = (
    (("reviewer", "red-team", "auditor"), "lint"),
    (("qa", "tester", "benchmark"), "probe"),
    (("implementer", "installer", "producer", "builder"), "kernel"),
    (("architect", "spec-writer", "designer", "strategist", "planner"), "grid"),
    (("copywriter", "compiler", "translator", "writer"), "glyph"),
    (("specialist",), "index"),
    (("research", "analyst", "scout", "radar", "reverse", "recon", "exposure", "pcap"), "query"),
    (("browser", "extractor", "converter", "operator", "mail", "calendar"), "patch"),
)
BY_DOMAIN = {"development": "kernel", "quality": "lint", "research": "query", "security": "query",
             "marketing": "glyph", "product": "grid", "specialist": "index"}
FALLBACK = "patch"


def key(agent_id, agent):
    """What a choice is saved under for this agent (see the module docstring)."""
    if agent.get("orchestrator"):
        return HOST
    if agent.get("conductor"):
        return "conductor"
    if agent.get("swarm"):
        return agent.get("definition") or agent_id
    return agent_id


def default(agent_id, agent, domain=""):
    """The character an agent gets for its kind of work."""
    if agent.get("orchestrator"):
        return HOST
    if agent.get("conductor"):
        return "vector"
    if agent.get("tutor"):
        return "index"
    if not agent.get("swarm") and not agent.get("reports_to") and agent.get("team"):
        return "vector"  # a team's lead
    words = (agent.get("definition") or agent_id).lower()
    for needles, character in BY_WORD:
        if any(n in words for n in needles):
            return character
    return BY_DOMAIN.get(domain, FALLBACK)


def _domain(agent):
    if not agent.get("definition"):
        return ""
    import agentdefs
    entry = agentdefs.catalog().get(agent["definition"])
    return (entry or {}).get("domain", "")


def of(config, agent_id):
    """This agent's character id."""
    agent = config["agents"].get(agent_id) or {}
    if agent.get("orchestrator"):
        return HOST
    chosen = (config.get("characters") or {}).get(key(agent_id, agent))
    return chosen if chosen in CAST and chosen != HOST else default(agent_id, agent, _domain(agent))


def characters(config):
    """{agent id: character id} for every agent in the config (the swarm's included)."""
    return {agent_id: of(config, agent_id) for agent_id in config["agents"]}


def listing():
    return [{"id": cid, **c, "frames": list(FRAMES.get(cid, ()))} for cid, c in CAST.items()]


def of_catalog(config, catalog_id, domain=""):
    """The character of a swarm agent in the catalog: what every run of it gets."""
    chosen = (config.get("characters") or {}).get(catalog_id)
    if chosen in CAST and chosen != HOST:
        return chosen
    return default(catalog_id, {"swarm": True, "definition": catalog_id}, domain)


def _save(saved_under, character, usual):
    if character and (character not in CAST or character == HOST):
        raise ValueError("There's no such character")
    clean = config_store.without_swarm(config_store.load())
    chosen = dict(clean.get("characters") or {})
    if character and character != usual:
        chosen[saved_under] = character
    else:
        chosen.pop(saved_under, None)
    clean["characters"] = chosen
    config_store.save(clean)


def choose(agent_id, character):
    """Give this agent (and every agent saved under the same key) another character; None or
    "" goes back to the default. Lago keeps his own."""
    config = config_store.load()
    agent = config["agents"].get(agent_id)
    if agent is None:
        raise ValueError("There's no such agent")
    if agent.get("orchestrator"):
        raise ValueError("Lago is always Lago: pick who he is on his page")
    _save(key(agent_id, agent), character, default(agent_id, agent, _domain(agent)))
    return of(config_store.load(), agent_id)


def choose_for_catalog(catalog_id, character):
    """The same, from the catalog: every run of this swarm agent, past and future."""
    import agentdefs
    entry = agentdefs.catalog().get(catalog_id)
    if entry is None:
        raise ValueError("There's no such agent in the catalog")
    _save(catalog_id, character, default(catalog_id, {"swarm": True, "definition": catalog_id}, entry.get("domain", "")))
    return of_catalog(config_store.load(), catalog_id, entry.get("domain", ""))


def prompt_section(config, agent_id):
    """The lines that give an agent its character's temperament."""
    cid = of(config, agent_id)
    if cid == HOST:
        return ""
    c = CAST[cid]
    return ("## Your character\n"
            f"In Lago Agents every agent is one of a crew of AIs, each with a temperament of its "
            f"own. Yours is {c['name']}'s: {c['manner']} Let it show in how you write your "
            "messages and results, never in what you do or how carefully you do it, and keep "
            "your own name and role.")
