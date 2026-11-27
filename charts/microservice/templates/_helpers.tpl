{{/* Chart name, overridable. */}}
{{- define "microservice.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Fully qualified name. If the release name already contains the name
(e.g. release "orders-svc" with nameOverride "orders-svc"), don't repeat it.
*/}}
{{- define "microservice.fullname" -}}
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

{{- define "microservice.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* Selector labels: stable for the life of the release (never add version here). */}}
{{- define "microservice.selectorLabels" -}}
app.kubernetes.io/name: {{ include "microservice.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{- define "microservice.labels" -}}
helm.sh/chart: {{ include "microservice.chart" . }}
{{ include "microservice.selectorLabels" . }}
app.kubernetes.io/version: {{ include "microservice.imageTag" . | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
app.kubernetes.io/part-of: eks-microservices-platform
{{- end }}

{{- define "microservice.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "microservice.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{- define "microservice.imageTag" -}}
{{- default .Chart.AppVersion .Values.image.tag }}
{{- end }}

{{- define "microservice.image" -}}
{{- $repo := required "image.repository is required" .Values.image.repository }}
{{- printf "%s:%s" $repo (include "microservice.imageTag" .) }}
{{- end }}

{{/* Env shared by the app and migration containers: ConfigMap + Secret refs + extras. */}}
{{- define "microservice.envFrom" -}}
{{- if .Values.config -}}
envFrom:
  - configMapRef:
      name: {{ include "microservice.fullname" . }}
{{- end }}
{{- end }}

{{- define "microservice.env" -}}
{{- if or .Values.secret.env .Values.extraEnv -}}
env:
  {{- if .Values.secret.env }}
  {{- $secretName := required "secret.name is required when secret.env is set" .Values.secret.name }}
  {{- range $envName, $key := .Values.secret.env }}
  - name: {{ $envName }}
    valueFrom:
      secretKeyRef:
        name: {{ $secretName }}
        key: {{ $key }}
  {{- end }}
  {{- end }}
  {{- with .Values.extraEnv }}
  {{- toYaml . | nindent 2 }}
  {{- end }}
{{- end }}
{{- end }}

{{- define "microservice.dbBootstrapServiceAccountName" -}}
{{- default (printf "%s-db-bootstrap" (include "microservice.fullname" .)) .Values.dbBootstrap.serviceAccount.name | trunc 63 | trimSuffix "-" }}
{{- end }}
