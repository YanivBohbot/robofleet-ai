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

{{/*
Selector labels of one component: the labels a Service or a StatefulSet uses to find its pods.
A StatefulSet's selector can never change after creation, so these hold only what never changes
(no version, no chart version). Call it with a dict:
  {{ include "robofleet.selectorLabels" (dict "root" $ "component" "postgres") }}
*/}}
{{- define "robofleet.selectorLabels" -}}
app.kubernetes.io/name: {{ .root.Chart.Name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{/*
All labels of one component's objects: the shared labels plus its component label.
*/}}
{{- define "robofleet.componentLabels" -}}
{{ include "robofleet.labels" .root }}
app.kubernetes.io/component: {{ .component }}
{{- end }}

{{/*
The container security settings every store uses: no privilege escalation, no Linux capability,
a read-only root filesystem (each store mounts small emptyDirs where it must write).
*/}}
{{- define "robofleet.containerSecurityContext" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: true
capabilities:
  drop: [ALL]
{{- end }}
