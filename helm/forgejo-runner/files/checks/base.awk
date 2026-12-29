# Prints the image a Dockerfile's last stage is built on, following stage names and
# ARG defaults. Prints nothing for scratch or for a name it can't work out, so the image
# check then treats every file as the build's own.
function expand(s,    out, name) {
  out = ""
  while (match(s, /\$\{[A-Za-z_][A-Za-z0-9_]*\}|\$[A-Za-z_][A-Za-z0-9_]*/)) {
    name = substr(s, RSTART, RLENGTH)
    gsub(/[${}]/, "", name)
    if (!(name in arg)) return ""
    out = out substr(s, 1, RSTART - 1) arg[name]
    s = substr(s, RSTART + RLENGTH)
  }
  out = out s
  return index(out, "$") ? "" : out
}
{
  line = line $0
  if (sub(/\\[ \t\r]*$/, "", line)) next
  $0 = line
  line = ""
}
/^[ \t]*#/ || NF == 0 { next }
toupper($1) == "ARG" && !from {
  for (i = 2; i <= NF; i++) {
    eq = index($i, "=")
    if (eq) {
      value = substr($i, eq + 1)
      gsub(/^["']|["']$/, "", value)
      arg[substr($i, 1, eq - 1)] = value
    }
  }
  next
}
toupper($1) == "FROM" {
  from = 1
  i = 2
  while (substr($i, 1, 2) == "--") i++
  image = expand($i)
  if (tolower(image) in stage) image = stage[tolower(image)]
  if (toupper($(i + 1)) == "AS") stage[tolower($(i + 2))] = image
  last = image
}
END {
  if (last != "" && tolower(last) != "scratch") print last
}
