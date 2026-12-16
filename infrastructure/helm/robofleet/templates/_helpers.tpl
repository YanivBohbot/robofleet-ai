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

{{/*
Step K3. The Helm hook annotations of a setup Job. Call it with a dict:
  {{ include "robofleet.jobHookAnnotations" (dict "weight" 10) }}
- post-install: on a fresh install the stores are created in the same release, so a pre-install
  Job would start before they exist. post-install runs once every object of the release is sent
  (not once it is Ready: Helm 4's default `--wait=hookOnly` waits for hooks only, hence the wait
  init containers).
- pre-upgrade: on an upgrade the stores already exist, and the migrations must be applied before
  the new application pods roll out (step K4), not after (the usual migration pattern).
- The weight orders them: Helm runs the hooks one by one, lowest weight first, and waits for each
  Job to complete before the next. A failed Job stops the install or upgrade.
- before-hook-creation: the previous run's Job is deleted just before the new one is created (else
  the second `helm upgrade` fails with "already exists"). Succeeded and failed Jobs are kept until
  then, so `kubectl logs job/<name>` works after the upgrade. Hook objects are NOT part of the
  release: `helm uninstall` leaves them (delete them with `kubectl delete jobs -l
  app.kubernetes.io/component=setup-job -n <namespace>`).
*/}}
{{- define "robofleet.jobHookAnnotations" -}}
helm.sh/hook: post-install,pre-upgrade
helm.sh/hook-weight: {{ .weight | quote }}
helm.sh/hook-delete-policy: before-hook-creation
{{- end }}

{{/*
Step K3. The pod settings every setup Job shares: never restart a container in place (the Job
makes a new pod, so a failed pod keeps its logs), no API token (the Jobs never call Kubernetes),
no injected *_SERVICE_HOST variables, and a non-root numeric user. Call it with a dict:
  {{ include "robofleet.jobPodSpec" (dict "root" $ "uid" 10001) }}
*/}}
{{- define "robofleet.jobPodSpec" -}}
restartPolicy: Never
automountServiceAccountToken: false
enableServiceLinks: false
securityContext:
  runAsNonRoot: true
  runAsUser: {{ .uid }}
  runAsGroup: {{ .uid }}
  seccompProfile:
    type: RuntimeDefault
{{- end }}

{{/*
Step K3. The Job-level settings: a few retries with Kubernetes' exponential back-off (10 s, 20 s,
40 s...), and a deadline after which the Job fails instead of hanging the Helm command.
*/}}
{{- define "robofleet.jobSpec" -}}
backoffLimit: {{ .Values.jobs.backoffLimit }}
activeDeadlineSeconds: {{ .Values.jobs.activeDeadlineSeconds }}
{{- end }}

{{/*
Step K4. The pod settings every application Deployment shares: no API token (no app calls
Kubernetes), no injected *_SERVICE_HOST / *_PORT variables (the `backend` Service would inject
BACKEND_PORT=tcp://10.96.x.x:3000, which the backend reads as its own port and refuses), and a
non-root numeric user (the K1 images' uid). Call it with a dict:
  {{ include "robofleet.appPodSpec" (dict "uid" 10001) }}
*/}}
{{- define "robofleet.appPodSpec" -}}
automountServiceAccountToken: false
enableServiceLinks: false
securityContext:
  runAsNonRoot: true
  runAsUser: {{ .uid }}
  runAsGroup: {{ .uid }}
  seccompProfile:
    type: RuntimeDefault
{{- end }}
