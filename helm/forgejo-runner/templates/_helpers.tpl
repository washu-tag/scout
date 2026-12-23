{{- define "forgejo-runner.labels" -}}
app.kubernetes.io/name: forgejo-runner
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version | replace "+" "_" }}
{{- end -}}

{{- define "forgejo-runner.cleanupContainer" -}}
env:
  - { name: HOME, value: /home/kubectl }
volumeMounts:
  - { name: home, mountPath: /home/kubectl }
resources:
  requests: { cpu: 10m, memory: 32Mi }
  limits: { memory: 128Mi }
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities: { drop: [ALL] }
{{- end -}}
