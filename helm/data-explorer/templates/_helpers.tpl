{{- define "data-explorer.labels" -}}
app.kubernetes.io/name: data-explorer
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}
{{- define "data-explorer.selector" -}}
app.kubernetes.io/name: data-explorer
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}
{{- define "data-explorer.host" -}}{{ required "domain is required" .Values.domain | printf "%s.%s" .Values.subdomain }}{{- end }}
{{- define "data-explorer.issuer" -}}{{ .Values.settings.oidcIssuer | default (printf "https://keycloak.%s/realms/scout" .Values.domain) }}{{- end }}
{{/* A secret value that survives upgrades: the one the Secret already holds, else a new one. */}}
{{- define "data-explorer.keep" -}}
{{- $ctx := index . 0 -}}{{- $name := index . 1 -}}{{- $key := index . 2 -}}
{{- $existing := lookup "v1" "Secret" $ctx.Release.Namespace $name -}}
{{- if and $existing (index $existing.data $key) -}}{{ index $existing.data $key | b64dec }}{{- else -}}{{ randAlphaNum 48 }}{{- end -}}
{{- end }}
