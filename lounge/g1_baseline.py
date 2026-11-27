"""Sanitized five-sample native fixture capture from tools/measure-g1.py (2026-11-27)."""

CLI_VERSION_TIMINGS = {
    "pi": (201, 142, 139, 139, 137),
    "codex": (88, 43, 43, 45, 43),
    "claude": (26, 12, 12, 13, 13),
    "kimi": (390, 243, 241, 267, 256),
    "antigravity": (323, 57, 56, 54, 55),
}

PI_PRESETS = {
    "nativeClean": {
        "visibleSkills": 0,
        "duplicateSkills": 0,
        "skillDescriptionBytes": 0,
        "tools": ('read', 'bash', 'edit', 'write'),
        "toolProjectionBytes": 2717,
        "systemPromptBytes": 2437,
        "firstFixtureRequestMs": (234, 169, 167, 161, 162),
        "fullScriptedTurnMs": (244, 177, 174, 168, 170),
        "fileReadCriterion": 1,
        "reviewDigest": None,
    },
    "minimalCoding": {
        "visibleSkills": 0,
        "duplicateSkills": 0,
        "skillDescriptionBytes": 0,
        "tools": ('read', 'edit', 'write', 'bash'),
        "toolProjectionBytes": 2717,
        "systemPromptBytes": 2437,
        "firstFixtureRequestMs": (232, 166, 164, 164, 162),
        "fullScriptedTurnMs": (241, 173, 172, 172, 170),
        "fileReadCriterion": 1,
        "reviewDigest": 'a7c6a6de3c993da022dfb1f91919a8046cf042e51e90bf41b24a883bb0e7a794',
    },
    "dailyDraft": {
        "visibleSkills": 3,
        "duplicateSkills": 0,
        "skillDescriptionBytes": 722,
        "tools": ('read', 'grep', 'find', 'ls', 'edit', 'write', 'bash'),
        "toolProjectionBytes": 4873,
        "systemPromptBytes": 4272,
        "firstFixtureRequestMs": (237, 173, 167, 166, 167),
        "fullScriptedTurnMs": (246, 181, 174, 174, 175),
        "fileReadCriterion": 1,
        "reviewDigest": '7257d2e128dfccfb03e0ec7036e72fdc024f860c512140b95cb0d0e034a172ec',
    },
    "reviewerProjection": {
        "visibleSkills": 0,
        "duplicateSkills": 0,
        "skillDescriptionBytes": 0,
        "tools": ('read', 'grep', 'find', 'ls'),
        "toolProjectionBytes": 2811,
        "systemPromptBytes": 1952,
        "firstFixtureRequestMs": (245, 169, 162, 160, 161),
        "fullScriptedTurnMs": (255, 177, 169, 168, 168),
        "fileReadCriterion": 1,
        "reviewDigest": '0aeccf792d60c64d9f87e63def4966f538231c8737146f1267ca86f45c41f372',
    },
}

PI_PDF = {
    "default": {
        "popplerProcesses": 0,
        "skills": 0,
        "systemPromptBytes": 2007,
        "toolDescriptionsBytes": 551,
        "toolProjectionBytes": 1168,
        "tools": 2,
        "fullTurnMs": (293, 293, 296, 305, 314),
    },
    "enabled": {
        "popplerProcesses": 1,
        "skills": 0,
        "systemPromptBytes": 2007,
        "toolDescriptionsBytes": 612,
        "toolProjectionBytes": 1418,
        "tools": 3,
        "fullTurnMs": (369, 359, 340, 345, 337),
    },
    "restored": {
        "popplerProcesses": 0,
        "skills": 0,
        "systemPromptBytes": 2007,
        "toolDescriptionsBytes": 551,
        "toolProjectionBytes": 1168,
        "tools": 2,
        "fullTurnMs": (165, 170, 172, 172, 173),
    },
}

KIMI_PDF = {
    "visibleSkills": 18,
    "tools": 25,
    "descriptionBytes": 24432,
    "toolSchemaBytes": 47614,
    "systemBytes": 18366,
    "loopbackRequestBytes": [[67343], [67591, 78476, 78958], [67343]],
    "fullTurnMs": ((1520, 2813, 1151), (2640, 1544, 1849), (2620, 1953, 1075), (1241, 960, 2496), (1601, 2869, 971)),
}
