# ml's commands, metrics and dates, in a list that opens under the line while you type.
# Turn it on with this line in ~/.zshrc:  source <(ml completion zsh)
# Tab goes into the list, the arrows move, Enter picks.

(( $+functions[compdef] )) || { autoload -Uz compinit && compinit -i }
zmodload zsh/complist
autoload -Uz add-zle-hook-widget add-zsh-hook

typeset -g _ml_asked= _ml_looked=
typeset -gi _ml_tab=0 _ml_typing=0
typeset -ga _ml_answer=()

_ml() {
  local -a lines names shown expl
  local line text asked="$PWD"$'\n'"${(F)words[1,CURRENT-1]}"
  integer wide=0 more=0
  if (( _ml_typing )); then
    compostfuncs+=(_ml_only_list)
  else
    _ml_tab=1
  fi
  if [[ $asked != $_ml_asked ]]; then  # once for each new word, not for each letter
    # The installed ml, by its name: typing ./ml must not run a file before Enter does.
    _ml_answer=("${(@f)$(${${(Q)words[1]}:t} completion --words "${(@Q)words[2,CURRENT-1]}" 2>/dev/null)}")
    _ml_asked=$asked
  fi
  if [[ $_ml_answer[1] == /* ]]; then
    (( _ml_typing )) || _files
    return
  fi
  lines=(${(M)_ml_answer:#${(b)PREFIX}*})
  [[ $PREFIX == -* || $lines[1] == -* ]] || lines=(${lines:#-*})  # flags wait for a -, or for their turn
  if (( _ml_typing )); then
    (( $#lines == 1 )) && [[ $PREFIX == ${lines[1]%%$'\t'*} ]] && return 1  # it is typed in full
    (( $#lines > 8 )) && { more=$(( $#lines - 8 )); lines=($lines[1,8]) }
  fi
  (( $#lines )) || return 1
  names=("${(@)lines%%$'\t'*}")
  for text in $names; do (( $#text > wide )) && wide=$#text; done
  for line in $lines; do
    text="${(r:wide+3:)${line%%$'\t'*}}${line#*$'\t'}"
    shown+=("${text[1,COLUMNS-1]}")
  done
  local -a glue=()
  [[ $names[1] == *= ]] && glue=(-S '')  # --filter channel__name=, and its value goes right after
  compstate[list_max]=10000  # a long list scrolls, without asking first
  _comp_colors+=('ma=48;5;99;38;5;231')
  _wanted -V ml expl '' compadd -l "${glue[@]}" -d shown -a -- names
  (( more )) && compadd -V ml-more -x "%F{8}+$more more, press Tab%f"
  return 0
}

# A list that opens by itself never types anything into the line.
_ml_only_list() { compstate[insert]= }

compdef _ml ml metric-layer
zstyle -e ':completion:*:ml' menu '(( _ml_typing )) || reply=(yes select)'  # Tab goes into the list
zstyle ':completion:*:ml' list-colors '=(#b)([^ ]##)*=2=1;38;5;99'

# Opens the list after a letter or a backspace on a line that starts with ml. It only looks at the
# line, so the keys keep doing what they do, whatever else has changed them.
_ml_look() {
  emulate -L zsh
  setopt extended_glob no_beep no_list_beep
  local typing='(self-insert|backward-delete-char|bracketed-paste)' ml='(|*[;&|])[[:space:]]#([^[:space:]]#/|)(ml|metric-layer) *'
  [[ $LASTWIDGET == ${~typing} ]] || { _ml_tab=0; return }
  (( _ml_tab || _ml_typing )) && return  # in the list already
  [[ $LBUFFER != $_ml_looked ]] || return
  _ml_looked=$LBUFFER
  [[ -z $RBUFFER && $LBUFFER == ${~ml} ]] || return
  (( PENDING || KEYS_QUEUED_COUNT )) && return  # still typing: wait for the last key
  local -i _ml_typing=1
  zle list-choices 2>/dev/null
}
add-zle-hook-widget line-pre-redraw _ml_look

_ml_fresh() { _ml_asked= _ml_looked= _ml_tab=0 }  # a build in between may have changed the metrics
add-zsh-hook precmd _ml_fresh
