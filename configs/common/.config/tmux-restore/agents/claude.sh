# shellcheck shell=bash
# Replaces tmux-restore's claude adapter, keeping its lookup, so that a coordinator's pane comes
# back taking one turn while it had work running. A reboot kills a coordinator's background waits, Monitors and cron jobs
# with its process, and tmux restores none of tmuxctl's pane marks. Restored idle, it would hold
# its build until a person typed. Every other conversation comes back idle, as the stock adapter
# brings it, because a first prompt would start a turn in sessions that the user left cold.
#
# tmux-restore sources its own claude.sh ahead of this file, and this one wraps its claude_resume.

declare -F claude_resume >/dev/null || return 0
if ! declare -F claude_resume_stock >/dev/null; then
  stock_definition=$(declare -f claude_resume)
  eval "claude_resume_stock${stock_definition#claude_resume}"
  unset stock_definition
fi

# claude_coordinator_window PID: prints the name of the window holding PID's pane, when tmuxctl
# marked that pane @place_role coordinator. It walks up PID's parents to a pane's own process,
# because a pane may run claude under a shell.
claude_coordinator_window() {
  local pid=$1 pane_pid role window
  [[ -n ${claude_panes+set} ]] \
    || claude_panes=$(tmux list-panes -a -F '#{pane_pid}	#{@place_role}	#{window_name}' 2>/dev/null)
  while [[ -n $pid && $pid -gt 1 ]]; do
    while IFS=$'\t' read -r pane_pid role window; do
      [[ $pane_pid == "$pid" ]] || continue
      [[ $role == coordinator ]] && printf '%s\n' "$window"
      return
    done <<<"$claude_panes"
    pid=$(proc_ppid "$pid") || return 1
  done
  return 1
}

# claude_has_work_running PID: succeeds while PID's session is in a turn (busy) or waits at its
# prompt on background shells (shell). Those shells are a coordinator's armed waits. A coordinator
# reading idle has none, so it comes back idle like any other session.
claude_has_work_running() {
  local status
  status=$(jq -r '.status // empty' "$(claude_dir)/sessions/$1.json" 2>/dev/null)
  [[ $status == busy || $status == shell ]]
}

claude_restored_coordinator_prompt() {
  printf '%s' "This session was restored after its process was killed, by a reboot or a restart" \
    " of the tmux server. The process took every background command, Monitor, scheduled wakeup" \
    " and cron job with it, and its SendMessage name too. Claim this pane again with: muxctl" \
    " coordinator claim '$1'. Then read where the work stands from its records rather than your" \
    " transcript, re-arm each wait still open, re-announce your name to every live worker," \
    " and carry on."
}

claude_resume() {
  local command window
  command=$(claude_resume_stock "$@") || return 1
  # When nobody has typed in a conversation, it restores as --session-id, with nothing to re-arm.
  if [[ $command == "claude --resume "* ]] && claude_has_work_running "$1" \
    && window=$(claude_coordinator_window "$1") && [[ -n $window ]]; then
    printf '%s %q' "$command" "$(claude_restored_coordinator_prompt "$window")"
  else
    printf '%s' "$command"
  fi
}
