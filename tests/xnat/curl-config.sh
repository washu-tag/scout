#!/usr/bin/env bash
# Stream sensitive request fields to curl --config -, including through kubectl exec.
# Shell builtins keep their values out of child-process argument lists.
curl_config_line() {
  local value=$2
  value=${value//\\/\\\\}
  value=${value//\"/\\\"}
  value=${value//$'\n'/\\n}
  value=${value//$'\r'/\\r}
  value=${value//$'\t'/\\t}
  printf '%s = "%s"\n' "$1" "$value"
}

curl_config_request() {
  curl_config_line url "$4"
  curl_config_line request "$3"
  [ -z "$1" ] || curl_config_line user "$1:$2"
  if [ -n "${5:-}" ]; then
    curl_config_line header 'Content-Type: application/json'
    curl_config_line data "$5"
  fi
}
