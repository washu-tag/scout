{{/*
Expand the name of the chart.
*/}}
{{- define "scout-dashboards.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Fully qualified app name.
*/}}
{{- define "scout-dashboards.fullname" -}}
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
Chart name and version label.
*/}}
{{- define "scout-dashboards.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels.
*/}}
{{- define "scout-dashboards.labels" -}}
helm.sh/chart: {{ include "scout-dashboards.chart" . }}
{{ include "scout-dashboards.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels.
*/}}
{{- define "scout-dashboards.selectorLabels" -}}
app.kubernetes.io/name: {{ include "scout-dashboards.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Render a Superset database YAML for the Trino connection that reads one zone.
Takes a dict of Values, name, zone and uuid.
*/}}
{{- define "scout-dashboards.zoneDatabaseYaml" -}}
database_name: {{ .name }}
sqlalchemy_uri: trino://{{ .Values.trino.user }}@trino.{{ .Values.trino.namespace }}:{{ .Values.trino.port | default 8080 }}/delta{{- if eq (.Values.trino.scheme | default "http") "https" }}?http_scheme=https{{- end }}
cache_timeout: 1800
expose_in_sqllab: true
allow_run_async: false
allow_ctas: false
allow_cvas: false
allow_dml: false
allow_file_upload: false
extra:
  metadata_params: {}
  engine_params:
    connect_args:
      extra_credential: [[zone, {{ .zone }}]]
  metadata_cache_timeout: {}
  schemas_allowed_for_file_upload: []
impersonate_user: false
uuid: {{ .uuid }}
version: 1.0.0
{{- end -}}

{{/*
Render the Scout Data Lake database YAML, baking in the Trino connection.
Used both inside the ConfigMap and (indirectly via the ConfigMap hash) by the
import Job's checksum/config annotation.
*/}}
{{- define "scout-dashboards.databaseYaml" -}}
{{ include "scout-dashboards.zoneDatabaseYaml" (dict "Values" .Values "name" "Scout Data Lake" "zone" "clinical" "uuid" "9ed918e7-ef5a-4aa4-9574-f1946b58d520") }}
{{- end -}}

{{/*
Render the Scout Research Lake database YAML: the same Trino connection in the
research zone.
*/}}
{{- define "scout-dashboards.researchDatabaseYaml" -}}
{{ include "scout-dashboards.zoneDatabaseYaml" (dict "Values" .Values "name" "Scout Research Lake" "zone" "research" "uuid" "0db070de-f44e-4fda-99c7-8e8790019cbb") }}
{{- end -}}

{{/*
The bundles to install, as a JSON list: .Values.bundles.enabled, plus the
imaging bundle exactly when the research database its datasets belong to is
enabled.
*/}}
{{- define "scout-dashboards.bundles" -}}
{{- $bundles := without (.Values.bundles.enabled | default list) "imaging" -}}
{{- if .Values.researchDatabase.enabled -}}
{{- $bundles = append $bundles "imaging" -}}
{{- end -}}
{{- toJson $bundles -}}
{{- end -}}

{{/*
Render the configmap items list — one entry per enabled analytics file,
mapping the configmap key (file basename) to the mount path Superset's
import-dashboards command expects (analytics/<kind>/<file>, with the
bundle subdir dropped from the mount path). Iterates over the
scout-dashboards.bundles list so bundles can be toggled without touching
templates.
*/}}
{{- define "scout-dashboards.configMapItems" -}}
{{- range $bundle := include "scout-dashboards.bundles" . | fromJsonArray }}
{{- range $path, $_ := $.Files.Glob (printf "files/analytics/charts/%s/*.yaml" $bundle) }}
- key: {{ base $path }}
  path: analytics/charts/{{ base $path }}
{{- end }}
{{- range $path, $_ := $.Files.Glob (printf "files/analytics/dashboards/%s/*.yaml" $bundle) }}
- key: {{ base $path }}
  path: analytics/dashboards/{{ base $path }}
{{- end }}
{{- range $path, $_ := $.Files.Glob (printf "files/analytics/datasets/Scout_Data_Lake/%s/*.yaml" $bundle) }}
- key: {{ base $path }}
  path: analytics/datasets/Scout_Data_Lake/{{ base $path }}
{{- end }}
{{- range $path, $_ := $.Files.Glob (printf "files/analytics/datasets/Scout_Research_Lake/%s/*.yaml" $bundle) }}
- key: {{ base $path }}
  path: analytics/datasets/Scout_Research_Lake/{{ base $path }}
{{- end }}
{{- end }}
- key: metadata.yaml
  path: analytics/metadata.yaml
- key: Scout_Data_Lake.yaml
  path: analytics/databases/Scout_Data_Lake.yaml
{{- if .Values.researchDatabase.enabled }}
- key: Scout_Research_Lake.yaml
  path: analytics/databases/Scout_Research_Lake.yaml
{{- end }}
- key: import.py
  path: import.py
{{- end -}}
