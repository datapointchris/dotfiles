# shellcheck shell=bash

DOTFILES_SHELL_DIR="${DOTFILES_SHELL_DIR:-$HOME/.local/shell}"
source "$DOTFILES_SHELL_DIR/colors.sh"

#@port-maintenance
#--> Sync the ports tree, upgrade every outdated port, and remove inactive versions
function port-maintenance() {
  color_green "$(print_section "MacPorts Maintenance")"
  echo

  color_blue "Syncing the ports tree and MacPorts itself..."
  color_green "sudo port -N selfupdate"
  sudo port -N selfupdate || return
  echo

  color_blue "Upgrading outdated ports..."
  color_green "sudo port -N upgrade outdated"
  sudo port -N upgrade outdated
  echo

  # An upgrade keeps the old version installed and inactive, so nothing else frees its space.
  color_blue "Removing inactive versions..."
  color_green "sudo port -N uninstall inactive"
  sudo port -N uninstall inactive
  echo

  color_blue "Removing dependencies nothing requests any more..."
  color_green "sudo port -N uninstall leaves"
  sudo port -N uninstall leaves
  echo

  color_green "Maintenance complete!"
}
