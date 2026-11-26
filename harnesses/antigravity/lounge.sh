agent-lounge() {
  local lounge_root="$HOME/Codefield/Agent_Lounge"
  local -a lounge_args=(--project Agent_Lounge --agent lounge)
  local lounge_dir
  while IFS= read -r lounge_dir; do
    if [[ -n "$lounge_dir" && "$lounge_dir" != \#* ]]; then
      lounge_args+=(--add-dir "$lounge_dir")
    fi
  done < "$lounge_root/repos/workspaces.txt"
  (cd "$lounge_root" && command agy "${lounge_args[@]}" "$@")
}
