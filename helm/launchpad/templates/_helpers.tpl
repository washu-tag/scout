{{/*
Expand the name of the chart.
*/}}
{{- define "launchpad.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
We truncate at 63 chars because some Kubernetes name fields are limited to this (by the DNS naming spec).
If release name contains chart name it will be used as a full name.
*/}}
{{- define "launchpad.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Create chart name and version as used by the chart label.
*/}}
{{- define "launchpad.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "launchpad.labels" -}}
helm.sh/chart: {{ include "launchpad.chart" . }}
{{ include "launchpad.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "launchpad.selectorLabels" -}}
app.kubernetes.io/name: {{ include "launchpad.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Create the name of the service account to use
*/}}
{{- define "launchpad.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "launchpad.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
A map without its null entries at any depth, as JSON.
*/}}
{{- define "launchpad.withoutNulls" -}}
{{- $out := dict }}
{{- range $key, $value := . }}
{{- if kindIs "map" $value }}
{{- $_ := set $out $key (include "launchpad.withoutNulls" $value | fromJson) }}
{{- else if not (kindIs "invalid" $value) }}
{{- $_ := set $out $key $value }}
{{- end }}
{{- end }}
{{- toJson $out }}
{{- end }}

{{/*
"true" when in-app notices are on (notifications.enabled, a bool or Flux's string), else "".
*/}}
{{- define "launchpad.notificationsEnabled" -}}
{{- if eq (toString .Values.notifications.enabled) "true" }}true{{- end }}
{{- end }}

{{/*
"true" when any discovery sidecar runs, so the pod needs its ServiceAccount token and ClusterRole.
*/}}
{{- define "launchpad.discovers" -}}
{{- if or .Values.catalog.discovery.enabled (include "launchpad.notificationsEnabled" .) }}true{{- end }}
{{- end }}

{{/*
A name people see, trimmed: empty, or ASCII letters, digits, spaces and . , - ( ) only,
starting with a letter or digit, at most 64 characters, as scout_common checks it.
Called with (list <value> "<key>").
*/}}
{{- define "launchpad.checkedName" -}}
{{- $name := index . 0 | default "" | toString | trim -}}
{{- if and $name (not (regexMatch "^[A-Za-z0-9][A-Za-z0-9 .,()-]{0,63}$" $name)) -}}
{{- fail (printf "%s may hold only ASCII letters, digits, spaces and . , - ( ), must start with a letter or digit, and may be at most 64 characters" (index . 1)) -}}
{{- end -}}
{{- $name -}}
{{- end }}

{{/*
"true" when the launchpad clears app logins; fails on settings it cannot do that with.
*/}}
{{- define "launchpad.clearAppLogins" -}}
{{- $auth := .Values.auth -}}
{{- $switch := toString $auth.clearAppLogins -}}
{{- if not (has $switch (list "true" "false")) -}}
{{- fail "auth.clearAppLogins must be true or false" -}}
{{- end -}}
{{- if eq $switch "true" -}}
{{- if not $auth.keycloak.enabled -}}
{{- fail "auth.clearAppLogins needs auth.keycloak.enabled" -}}
{{- end -}}
{{- if not $auth.edgeUserHeader -}}
{{- fail "auth.clearAppLogins needs auth.edgeUserHeader" -}}
{{- end -}}
true
{{- end -}}
{{- end }}

{{/*
The JSON value of auth.jupyterHubs and auth.appCookies.
*/}}
{{- define "launchpad.jupyterHubs" -}}
{{- range $index, $hub := .Values.auth.jupyterHubs -}}
{{- if not (and $hub.host $hub.basePath (kindIs "bool" $hub.userHosts)) -}}
{{- fail (printf "auth.jupyterHubs[%d] needs host, basePath and userHosts (true or false)" $index) -}}
{{- end -}}
{{- end -}}
{{- toJson .Values.auth.jupyterHubs -}}
{{- end }}

{{- define "launchpad.appCookies" -}}
{{- range $index, $cookie := .Values.auth.appCookies -}}
{{- if not (and $cookie.host $cookie.name $cookie.path) -}}
{{- fail (printf "auth.appCookies[%d] needs host, name and path" $index) -}}
{{- end -}}
{{- end -}}
{{- toJson .Values.auth.appCookies -}}
{{- end }}

{{- define "launchpad.excludedHosts" -}}
{{- range .Values.clearLoginRoute.excludedHosts }} && !Host(`{{ . }}`){{ end -}}
{{- end }}
