{{/*
The mapping list as compact JSON, after the deploy-time check. Same rules
as the reconciler's config.py; both are tested against
xnat-role-reconciler/tests/data/mapping-cases.json.
*/}}
{{- define "xnat-role-reconciler.mappingsJson" -}}
{{- $mappings := .Values.mappings -}}
{{- if not (kindIs "slice" $mappings) -}}
{{- fail "mappings must be a list" -}}
{{- end -}}
{{- $roles := list -}}
{{- range $i, $entry := $mappings -}}
{{- if not (kindIs "map" $entry) -}}
{{- fail (printf "mappings entry %d must be a map" $i) -}}
{{- end -}}
{{- range $key, $_ := $entry -}}
{{- if not (has $key (list "keycloak_group" "xnat_role" "dry_run" "retire")) -}}
{{- fail (printf "mappings entry %d: unknown field %s" $i $key) -}}
{{- end -}}
{{- end -}}
{{- $group := get $entry "keycloak_group" -}}
{{- $role := get $entry "xnat_role" -}}
{{- if not (and (kindIs "string" $group) (regexMatch "^/[^/\\x00-\\x1f]+$" $group) (eq $group (trim $group))) -}}
{{- fail (printf "mappings entry %d: keycloak_group must be a top-level group path" $i) -}}
{{- end -}}
{{- if not (and (kindIs "string" $role) $role (eq $role (trim $role)) (not (regexMatch "[./\\\\%?#;\\x00-\\x1f\\x7f]" $role))) -}}
{{- fail (printf "mappings entry %d: xnat_role is not a valid XNAT site role name" $i) -}}
{{- end -}}
{{- range $flag := list "dry_run" "retire" -}}
{{- if and (hasKey $entry $flag) (not (kindIs "bool" (get $entry $flag))) -}}
{{- fail (printf "mappings entry %d: %s must be true or false" $i $flag) -}}
{{- end -}}
{{- end -}}
{{- if has $role $roles -}}
{{- fail (printf "mappings: xnat_role %s appears in more than one entry" $role) -}}
{{- end -}}
{{- $roles = append $roles $role -}}
{{- end -}}
{{- toJson $mappings -}}
{{- end }}

{{/*
Fails on a top-level value the chart doesn't know (a misspelled dryRun as dry_run would
otherwise leave dry-run off), as the mapping check does inside an entry. A new value
in values.yaml goes on this list too, or the defaults stop rendering.
*/}}
{{- define "xnat-role-reconciler.checkKeys" -}}
{{- $known := list "global" "nameOverride" "fullnameOverride" "image" "serviceAccount" "keycloak" "xnat" "mappings" "dryRun" "accountSync" "logLevel" "port" "podAnnotations" "resources" "podSecurityContext" "securityContext" "networkPolicy" "dashboard" "nodeSelector" "tolerations" "affinity" -}}
{{- range $key, $_ := .Values -}}
{{- if not (has $key $known) -}}
{{- fail (printf "unknown value %s" $key) -}}
{{- end -}}
{{- end -}}
{{- end }}

{{- define "xnat-role-reconciler.dryRun" -}}
{{- if not (kindIs "bool" .Values.dryRun) -}}
{{- fail "dryRun must be true or false" -}}
{{- end -}}
{{- .Values.dryRun -}}
{{- end }}

{{- define "xnat-role-reconciler.accountSync" -}}
{{- if not (kindIs "bool" .Values.accountSync.enabled) -}}
{{- fail "accountSync.enabled must be true or false" -}}
{{- end -}}
{{- .Values.accountSync.enabled -}}
{{- end }}

{{- define "xnat-role-reconciler.accountSyncDryRun" -}}
{{- if not (kindIs "bool" .Values.accountSync.dryRun) -}}
{{- fail "accountSync.dryRun must be true or false" -}}
{{- end -}}
{{- .Values.accountSync.dryRun -}}
{{- end }}
