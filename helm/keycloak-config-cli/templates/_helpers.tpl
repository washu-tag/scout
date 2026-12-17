{{/* vim: set filetype=mustache: */}}
{{/*
Expand the name of the chart.
*/}}
{{- define "keycloak-config-cli.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
We truncate at 63 chars because some Kubernetes name fields are limited to this (by the DNS naming spec).
If release name contains chart name it will be used as a full name.
*/}}
{{- define "keycloak-config-cli.fullname" -}}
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
The ConfigMap the realm documents are published to, and the Job mounts.

Upstream publishes them as a Secret (<fullname>-config-realms, overridable with
existingConfigSecret). The realm document names its credentials as
`$(env:...)` and carries none of them, so it does not have to be a Secret, and
as a ConfigMap it can be read and diffed like any other config. The name is
fixed rather than release-derived so a reader outside the chart can find it.
*/}}
{{- define "keycloak-config-cli.realmConfigMap" -}}
keycloak-base-realm
{{- end }}

{{/*
The default Trino AuthZ dimensions. Here rather than in values.yaml so Helm's
map coalesce cannot merge them back into a site's own set.
*/}}
{{- define "keycloak-config-cli.trinoAttributeFiltersDefault" -}}
allowed_facilities:
  column: sending_facility
{{- end }}

{{- define "keycloak-config-cli.trinoAttributeFilters" -}}
{{- if .Values.trinoAttributeFilters -}}
{{- toYaml .Values.trinoAttributeFilters -}}
{{- else -}}
{{- include "keycloak-config-cli.trinoAttributeFiltersDefault" . -}}
{{- end -}}
{{- end }}

{{/*
siteGroups as a JSON list, after checking each name: lowercase letters, digits
and hyphens, no `scout-` prefix (Scout's own groups), and no repeats.
*/}}
{{- define "keycloak-config-cli.siteGroups" -}}
{{- $seen := dict -}}
{{- range $group := .Values.siteGroups -}}
{{- $name := $group.name | default "" | toString -}}
{{- if not (regexMatch "^[a-z0-9][a-z0-9-]*$" $name) -}}
{{- fail (printf "siteGroups: name %q must be lowercase letters, digits and hyphens" $name) -}}
{{- end -}}
{{- if hasPrefix "scout-" $name -}}
{{- fail (printf "siteGroups: name %q uses the scout- prefix, which is reserved for Scout's own groups" $name) -}}
{{- end -}}
{{- if hasKey $seen $name -}}
{{- fail (printf "siteGroups: name %q is listed twice" $name) -}}
{{- end -}}
{{- $_ := set $seen $name true -}}
{{- end -}}
{{- .Values.siteGroups | default list | toJson -}}
{{- end }}

{{/*
The platform's name, XNAT when productName is empty.
*/}}
{{- define "keycloak-config-cli.productName" -}}
{{- include "keycloak-config-cli.checkedName" (list .Values.productName "productName") | default "XNAT" -}}
{{- end }}

{{/*
The name users see: the site's, or the platform's when siteName is empty.
*/}}
{{- define "keycloak-config-cli.siteName" -}}
{{- include "keycloak-config-cli.checkedName" (list .Values.siteName "siteName") | default (include "keycloak-config-cli.productName" .) -}}
{{- end }}

{{/*
legacyXnatGroups as a JSON list, after checking that each names scout-admin, scout-user
or a group in siteGroups.
*/}}
{{- define "keycloak-config-cli.legacyXnatGroups" -}}
{{- $known := list "scout-admin" "scout-user" -}}
{{- range $group := include "keycloak-config-cli.siteGroups" . | fromJsonArray -}}
{{- $known = append $known $group.name -}}
{{- end -}}
{{- range $name := .Values.legacyXnatGroups -}}
{{- if not (has ($name | toString) $known) -}}
{{- fail (printf "legacyXnatGroups: %q is not scout-admin, scout-user or a group in siteGroups" ($name | toString)) -}}
{{- end -}}
{{- end -}}
{{- .Values.legacyXnatGroups | default list | toJson -}}
{{- end }}

{{/*
Create chart name and version as used by the chart label.
*/}}
{{- define "keycloak-config-cli.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "keycloak-config-cli.labels" -}}
helm.sh/chart: {{ include "keycloak-config-cli.chart" . }}
{{ include "keycloak-config-cli.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "keycloak-config-cli.selectorLabels" -}}
app.kubernetes.io/name: {{ include "keycloak-config-cli.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
A name people see, trimmed: empty, or ASCII letters, digits, spaces and . , - ( ) only,
starting with a letter or digit, at most 64 characters, as scout_common checks it.
Called with (list <value> "<key>").
*/}}
{{- define "keycloak-config-cli.checkedName" -}}
{{- $name := index . 0 | default "" | toString | trim -}}
{{- if and $name (not (regexMatch "^[A-Za-z0-9][A-Za-z0-9 .,()-]{0,63}$" $name)) -}}
{{- fail (printf "%s may hold only ASCII letters, digits, spaces and . , - ( ), must start with a letter or digit, and may be at most 64 characters" (index . 1)) -}}
{{- end -}}
{{- $name -}}
{{- end }}
