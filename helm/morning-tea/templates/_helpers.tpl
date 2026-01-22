{{/*
Expand the name of the chart.
*/}}
{{- define "morning-tea.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "morning-tea.fullname" -}}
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
Create chart name and version as used by the chart label.
*/}}
{{- define "morning-tea.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "morning-tea.labels" -}}
helm.sh/chart: {{ include "morning-tea.chart" . }}
{{ include "morning-tea.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- with .Values.common.labels }}
{{ toYaml . }}
{{- end }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "morning-tea.selectorLabels" -}}
app.kubernetes.io/name: {{ include "morning-tea.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
API labels
*/}}
{{- define "morning-tea.api.labels" -}}
{{ include "morning-tea.labels" . }}
app.kubernetes.io/component: api
{{- end }}

{{- define "morning-tea.api.selectorLabels" -}}
{{ include "morning-tea.selectorLabels" . }}
app.kubernetes.io/component: api
{{- end }}

{{/*
Scheduler labels
*/}}
{{- define "morning-tea.scheduler.labels" -}}
{{ include "morning-tea.labels" . }}
app.kubernetes.io/component: scheduler
{{- end }}

{{- define "morning-tea.scheduler.selectorLabels" -}}
{{ include "morning-tea.selectorLabels" . }}
app.kubernetes.io/component: scheduler
{{- end }}

{{/*
Live Mode labels
*/}}
{{- define "morning-tea.liveMode.labels" -}}
{{ include "morning-tea.labels" . }}
app.kubernetes.io/component: live-mode
{{- end }}

{{- define "morning-tea.liveMode.selectorLabels" -}}
{{ include "morning-tea.selectorLabels" . }}
app.kubernetes.io/component: live-mode
{{- end }}

{{/*
Create the name of the service account to use
*/}}
{{- define "morning-tea.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "morning-tea.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
Create the secret name
*/}}
{{- define "morning-tea.secretName" -}}
{{- if .Values.secrets.existingSecret }}
{{- .Values.secrets.existingSecret }}
{{- else }}
{{- include "morning-tea.fullname" . }}-secrets
{{- end }}
{{- end }}

{{/*
Create the configmap name
*/}}
{{- define "morning-tea.configMapName" -}}
{{- include "morning-tea.fullname" . }}-config
{{- end }}

{{/*
Database URL
*/}}
{{- define "morning-tea.databaseUrl" -}}
{{- if .Values.postgresql.enabled }}
postgresql+asyncpg://{{ .Values.postgresql.auth.username }}:$(DATABASE_PASSWORD)@{{ include "morning-tea.fullname" . }}-postgresql:5432/{{ .Values.postgresql.auth.database }}
{{- else }}
postgresql+asyncpg://{{ .Values.externalDatabase.username }}:$(DATABASE_PASSWORD)@{{ .Values.externalDatabase.host }}:{{ .Values.externalDatabase.port }}/{{ .Values.externalDatabase.database }}?sslmode={{ .Values.externalDatabase.sslMode }}
{{- end }}
{{- end }}

{{/*
Redis URL
*/}}
{{- define "morning-tea.redisUrl" -}}
{{- if .Values.redis.enabled }}
redis://:$(REDIS_PASSWORD)@{{ include "morning-tea.fullname" . }}-redis-master:6379/0
{{- else }}
redis://:$(REDIS_PASSWORD)@{{ .Values.externalRedis.host }}:{{ .Values.externalRedis.port }}/0
{{- end }}
{{- end }}

{{/*
Image pull secrets
*/}}
{{- define "morning-tea.imagePullSecrets" -}}
{{- with .Values.global.imagePullSecrets }}
imagePullSecrets:
{{- toYaml . | nindent 2 }}
{{- end }}
{{- end }}
