_AGENT_LOUNGE_CODEX_ROOT="$HOME/Codefield/Agent_Lounge"

codex() {
  case "$PWD" in
    "$_AGENT_LOUNGE_CODEX_ROOT"|"$_AGENT_LOUNGE_CODEX_ROOT"/*) ;;
    *)
      command codex "$@"
      return
      ;;
  esac

  local -a rules=(
    "{path=\"$HOME/.agents/skills/grilling/SKILL.md\",enabled=false}"
  )
  local skill
  for skill in \
    ask-matt code-review codebase-design diagnosing-bugs domain-modeling \
    grill-me grill-with-docs handoff implement implement-spec \
    improve-codebase-architecture migrate-to-shoehorn pr prototype research \
    resolving-merge-conflicts retro setup-matt-pocock-skills setup-pre-commit \
    setup-ts-deep-modules tdd teach to-questionnaire to-spec to-tickets triage \
    wait-what wayfinder wizard writing-for-agents
  do
    rules+=("{path=\"$HOME/.codex/skills/$skill/SKILL.md\",enabled=false}")
  done
  local IFS=,
  command codex -c "skills.config=[${rules[*]}]" "$@"
}
