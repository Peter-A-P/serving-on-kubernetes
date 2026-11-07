{{- define "ballast.name" -}}{{ .Release.Name }}-server{{- end -}}

{{- define "ballast.labels" -}}
app.kubernetes.io/name: {{ include "ballast.name" . }}
app.kubernetes.io/part-of: ballast
project: ballast
{{- end -}}

{{- define "ballast.selector" -}}
app.kubernetes.io/name: {{ include "ballast.name" . }}
{{- end -}}
