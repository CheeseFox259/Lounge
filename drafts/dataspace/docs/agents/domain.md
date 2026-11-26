# Domain Docs

## Before exploring

Read the existing root `CONTEXT.md`, then read the ADRs in `docs/adr/` that are relevant to the current task. Do not rename or duplicate `CONTEXT.md` during setup.

If no ADR exists yet, continue without creating one. Domain modeling creates ADRs and updates domain vocabulary only when actual terms or decisions are resolved.

## File structure

```text
/
├── CONTEXT.md
└── docs/
    └── adr/
        └── NNNN-decision-title.md
```

Use the vocabulary defined in `CONTEXT.md` in issues, proposals, hypotheses, tests, and reviews. Surface any conflict with an existing ADR instead of silently overriding it.

A future migration to `GLOSSARY.md` is a separate, user-reviewed change.
