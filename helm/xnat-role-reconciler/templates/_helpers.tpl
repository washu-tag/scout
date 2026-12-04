{{- define "xnat-role-reconciler.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end }}

{{- define "xnat-role-reconciler.fullname" -}}
{{- default (include "xnat-role-reconciler.name" .) .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- end }}

{{- define "xnat-role-reconciler.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end }}

{{- define "xnat-role-reconciler.labels" -}}
helm.sh/chart: {{ include "xnat-role-reconciler.chart" . }}
{{ include "xnat-role-reconciler.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{- define "xnat-role-reconciler.selectorLabels" -}}
app.kubernetes.io/name: {{ include "xnat-role-reconciler.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}
