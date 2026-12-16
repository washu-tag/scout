{{/*
Expand the name of the chart.
*/}}
{{- define "report-viewer.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "report-viewer.fullname" -}}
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
Chart label.
*/}}
{{- define "report-viewer.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels.
*/}}
{{- define "report-viewer.labels" -}}
helm.sh/chart: {{ include "report-viewer.chart" . }}
{{ include "report-viewer.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels.
*/}}
{{- define "report-viewer.selectorLabels" -}}
app.kubernetes.io/name: {{ include "report-viewer.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Service account name.
*/}}
{{- define "report-viewer.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "report-viewer.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
A name people see, trimmed: empty, or ASCII letters, digits, spaces and . , - ( ) only,
starting with a letter or digit, at most 64 characters, as scout_common checks it.
Called with (list <value> "<key>").
*/}}
{{- define "report-viewer.checkedName" -}}
{{- $name := index . 0 | default "" | toString | trim -}}
{{- if and $name (not (regexMatch "^[A-Za-z0-9][A-Za-z0-9 .,()-]{0,63}$" $name)) -}}
{{- fail (printf "%s may hold only ASCII letters, digits, spaces and . , - ( ), must start with a letter or digit, and may be at most 64 characters" (index . 1)) -}}
{{- end -}}
{{- $name -}}
{{- end }}
