{{/*
Labels shared by every object of the chart, so `kubectl get all -l app.kubernetes.io/instance=<release>`
finds them. The keys are the Kubernetes recommended labels.
*/}}
{{- define "robofleet.labels" -}}
app.kubernetes.io/name: {{ .Chart.Name }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version }}
{{- end }}
