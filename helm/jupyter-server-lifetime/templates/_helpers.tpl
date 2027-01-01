{{- define "jupyter-server-lifetime.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end }}

{{- define "jupyter-server-lifetime.fullname" -}}
{{- default (include "jupyter-server-lifetime.name" .) .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- end }}

{{- define "jupyter-server-lifetime.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end }}

{{- define "jupyter-server-lifetime.labels" -}}
helm.sh/chart: {{ include "jupyter-server-lifetime.chart" . }}
{{ include "jupyter-server-lifetime.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{- define "jupyter-server-lifetime.selectorLabels" -}}
app.kubernetes.io/name: {{ include "jupyter-server-lifetime.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "jupyter-server-lifetime.notices" -}}
{{- if eq (toString .Values.notifications.enabled) "true" }}true{{ end -}}
{{- end }}

{{/* A secret value that survives upgrades: the one the Secret already holds, else a new one. */}}
{{- define "jupyter-server-lifetime.keep" -}}
{{- $ctx := index . 0 -}}{{- $name := index . 1 -}}{{- $key := index . 2 -}}
{{- $existing := lookup "v1" "Secret" $ctx.Release.Namespace $name -}}
{{- if and $existing (index $existing.data $key) -}}{{ index $existing.data $key | b64dec }}{{- else -}}{{ randAlphaNum 48 }}{{- end -}}
{{- end }}

{{- define "jupyter-server-lifetime.domain" -}}{{ required "domain is required" .Values.domain }}{{- end }}

{{- define "jupyter-server-lifetime.issuer" -}}
{{- .Values.keycloak.issuer | default (printf "https://keycloak.%s/realms/%s" (include "jupyter-server-lifetime.domain" .) .Values.keycloak.realm) | trimSuffix "/" -}}
{{- end }}

{{- define "jupyter-server-lifetime.hubHost" -}}{{ printf "%s.%s" .Values.hub.subdomain (include "jupyter-server-lifetime.domain" .) }}{{- end }}
