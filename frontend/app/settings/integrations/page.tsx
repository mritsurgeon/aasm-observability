"use client";

/**
 * AI Telemetry integration settings.
 *
 *   • Direct OTLP Endpoint — copy-paste Python / C# exporter setup snippets
 *   • Azure Event Hub      — Copilot Studio log ingestion (namespace/name/SAS)
 *   • O365 Activity API    — M365 Copilot audit ingestion (tenant/client/secret)
 *
 * Secrets are write-only: the backend returns "[REDACTED]" placeholders, and
 * re-saving with the placeholder leaves the stored secret untouched.
 */

import { useEffect, useState } from "react";
import Link from "next/link";
import { api, IntegrationKind, IntegrationsState } from "@/lib/api";

const OTLP_PATH = "/telemetry/otlp/v1/traces";

function useApiBase() {
  const [base, setBase] = useState("http://localhost:8000");
  useEffect(() => {
    setBase(process.env.NEXT_PUBLIC_API_URL || `${window.location.protocol}//${window.location.hostname}:8000`);
  }, []);
  return base;
}

function Field({ label, value, onChange, placeholder, type = "text" }: {
  label: string; value: string; onChange: (v: string) => void; placeholder?: string; type?: string;
}) {
  return (
    <label className="block">
      <span className="text-[10px] text-gray-500 uppercase tracking-wide">{label}</span>
      <input
        type={type} value={value} placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
        className="mt-1 w-full bg-gray-800 border border-gray-700 rounded px-2.5 py-1.5 text-sm text-gray-200 font-mono focus:border-blue-600 focus:outline-none"
      />
    </label>
  );
}

function CodeBlock({ title, code }: { title: string; code: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div>
      <div className="flex items-center justify-between mb-1">
        <span className="text-[10px] text-gray-500 uppercase tracking-wide">{title}</span>
        <button
          onClick={() => { navigator.clipboard.writeText(code); setCopied(true); setTimeout(() => setCopied(false), 1500); }}
          className="text-[10px] text-blue-400 hover:underline"
        >{copied ? "copied ✓" : "copy"}</button>
      </div>
      <pre className="text-[11px] text-green-400 bg-gray-950 border border-gray-800 rounded p-3 overflow-auto font-mono leading-relaxed">{code}</pre>
    </div>
  );
}

function Section({ title, subtitle, children }: { title: string; subtitle: string; children: React.ReactNode }) {
  return (
    <section className="bg-gray-900 border border-gray-700 rounded-lg p-5 space-y-4">
      <div>
        <h2 className="text-base font-semibold text-gray-200">{title}</h2>
        <p className="text-xs text-gray-500 mt-0.5">{subtitle}</p>
      </div>
      {children}
    </section>
  );
}

type TestState = { ok: boolean; detail: string } | "loading" | null;

export default function IntegrationsPage() {
  const base = useApiBase();
  const [state, setState] = useState<IntegrationsState | null>(null);
  const [o3, setO3]   = useState({ enabled: false, tenant_id: "", client_id: "", client_secret: "", graph_enrichment: false });
  const [ai, setAi]   = useState({ enabled: false, app_id: "", auth_method: "api_key", api_key: "", tenant_id: "", client_id: "", client_secret: "" });
  const [test, setTest] = useState<Record<string, TestState>>({});
  const [saved, setSaved] = useState<Record<string, boolean>>({});

  useEffect(() => {
    api.getIntegrations().then((s) => {
      setState(s);
      // Secrets come back as the "[REDACTED]" placeholder. Never load that into
      // the input — an empty field means "keep the stored secret" on save/test.
      setO3({ enabled: s.o365.enabled, tenant_id: s.o365.config.tenant_id ?? "", client_id: s.o365.config.client_id ?? "", client_secret: "", graph_enrichment: !!s.o365.config.graph_enrichment });
      setAi({
        enabled: s.appinsights.enabled,
        app_id: s.appinsights.config.app_id ?? "",
        auth_method: (s.appinsights.config.auth_method as string) || (s.appinsights.config.tenant_id ? "entra" : "api_key"),
        api_key: "", tenant_id: s.appinsights.config.tenant_id ?? "",
        client_id: s.appinsights.config.client_id ?? "", client_secret: "",
      });
    }).catch(() => {});
  }, []);

  const o3SecretStored = !!state?.o365.config.client_secret;
  const aiKeyStored    = !!state?.appinsights.config.api_key;
  const aiSecretStored = !!state?.appinsights.config.client_secret;

  const runTest = async (kind: IntegrationKind, config: Record<string, string | boolean>) => {
    setTest((t) => ({ ...t, [kind]: "loading" }));
    try {
      const r = await api.testIntegration(kind, { enabled: true, config });
      setTest((t) => ({ ...t, [kind]: r }));
    } catch (e) {
      setTest((t) => ({ ...t, [kind]: { ok: false, detail: String(e) } }));
    }
  };

  const save = async (kind: IntegrationKind, enabled: boolean, config: Record<string, string | boolean>) => {
    await api.saveIntegration(kind, { enabled, config });
    setSaved((s) => ({ ...s, [kind]: true }));
    setTimeout(() => setSaved((s) => ({ ...s, [kind]: false })), 2000);
  };

  // App Insights payload: always the Application ID + the chosen auth method's
  // fields only, so switching methods doesn't leave stale credentials in play.
  const aiConfig = (): Record<string, string> =>
    ai.auth_method === "api_key"
      ? { app_id: ai.app_id, auth_method: "api_key", api_key: ai.api_key }
      : { app_id: ai.app_id, auth_method: "entra", tenant_id: ai.tenant_id, client_id: ai.client_id, client_secret: ai.client_secret };

  const sdkCode =
`import arsp_sdk as arsp

arsp.init(
    agent_id="Research Assistant",
    endpoint="${base}",
)
# Your agent code runs unchanged. LangChain, CrewAI, OpenAI, Gemini,
# Ollama, ChromaDB, Pinecone, httpx & requests are auto-instrumented.`;

  const pyCode =
`from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.resources import Resource
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.trace.export import BatchSpanProcessor

provider = TracerProvider(resource=Resource.create({"service.name": "my-agent"}))
provider.add_span_processor(BatchSpanProcessor(
    OTLPSpanExporter(endpoint="${base}${OTLP_PATH}?source=custom")
))`;

  const csCode =
`using OpenTelemetry;
using OpenTelemetry.Trace;

using var tracer = Sdk.CreateTracerProviderBuilder()
    .AddSource("MyAgent")
    .ConfigureResource(r => r.AddService("my-agent"))
    .AddOtlpExporter(o => {
        o.Endpoint = new Uri("${base}${OTLP_PATH}?source=foundry");
        o.Protocol = OtlpExportProtocol.HttpProtobuf;
    })
    .Build();`;

  const TestResult = ({ kind }: { kind: string }) => {
    const t = test[kind];
    if (t === "loading") return <span className="text-xs text-gray-400">testing…</span>;
    if (!t) return null;
    return <span className={`text-xs ${t.ok ? "text-green-400" : "text-red-400"}`}>{t.ok ? "✓ " : "✗ "}{t.detail}</span>;
  };

  return (
    <div className="min-h-screen bg-gray-950 text-gray-100">
      <header className="border-b border-gray-800 bg-gray-900 px-6 py-3 flex items-center gap-3">
        <Link href="/" className="text-gray-500 hover:text-gray-300 text-sm">← Dashboard</Link>
        <span className="text-gray-600">/</span>
        <h1 className="text-lg font-semibold">AI Telemetry Integrations</h1>
      </header>

      <main className="max-w-3xl mx-auto p-6 space-y-5">
        {/* ARSP SDK (in-house agents) */}
        <Section title="ARSP SDK" subtitle="The recommended path for agents you control — drop-in auto-instrumentation, no code changes.">
          <div className="rounded-md border border-emerald-900/60 bg-emerald-950/30 px-3 py-2 text-[11px] text-emerald-200/90">
            <b>Active integration.</b> SDK agents post to <code className="text-emerald-300">/events</code> and populate
            every dashboard tab — Overview, Graph, 3D Graph, Tools, Timeline, Heatmap, Risk, Memory — plus Telemetry
            under the <span className="text-emerald-300">Custom</span> filter.
          </div>
          <CodeBlock title="Install" code="pip install ./sdk" />
          <CodeBlock title="Python" code={sdkCode} />
        </Section>

        {/* OTLP */}
        <Section title="Direct OTLP Endpoint" subtitle="Point any OpenTelemetry OTLP/HTTP exporter (Azure AI Foundry, or agents already instrumented with OpenTelemetry) at this endpoint.">
          <div className="rounded-md border border-blue-900/60 bg-blue-950/30 px-3 py-2 text-[11px] text-blue-200/90">
            <b>Already using <code className="text-blue-300">arsp_sdk</code>?</b> You don&apos;t need this — your SDK agents
            post to <code className="text-blue-300">/events</code> and already appear in Telemetry under the
            <span className="text-emerald-300"> Custom</span> filter. This endpoint is only for agents you can&apos;t add the SDK to.
          </div>
          <div className="flex items-center gap-2 text-sm">
            <span className="text-[10px] text-gray-500 uppercase tracking-wide w-20">Endpoint</span>
            <code className="flex-1 bg-gray-950 border border-gray-800 rounded px-2.5 py-1.5 text-green-400 font-mono text-xs">{base}{OTLP_PATH}</code>
            <span className="text-[10px] text-green-400 px-2 py-1 rounded bg-green-950 border border-green-800">live</span>
          </div>
          <p className="text-[11px] text-gray-500">Tag the source with <code className="text-gray-300">?source=foundry</code> or <code className="text-gray-300">?source=custom</code>.</p>
          <CodeBlock title="Python" code={pyCode} />
          <CodeBlock title="C# / .NET" code={csCode} />
        </Section>

        {/* O365 */}
        <Section title="O365 Activity API" subtitle="Ingest Microsoft 365 Copilot audit (CopilotInteraction) events via the Office 365 Management Activity API.">
          <div className="grid grid-cols-2 gap-3">
            <Field label="Tenant ID" value={o3.tenant_id} onChange={(v) => setO3({ ...o3, tenant_id: v })} placeholder="00000000-0000-0000-0000-000000000000" />
            <Field label="Client ID" value={o3.client_id} onChange={(v) => setO3({ ...o3, client_id: v })} placeholder="App registration client id" />
          </div>
          <Field label="Client Secret / Certificate" type="password" value={o3.client_secret} onChange={(v) => setO3({ ...o3, client_secret: v })} placeholder={o3SecretStored ? "•••••••• stored — leave blank to keep" : "client secret value"} />
          <p className="text-[11px] text-gray-500">Requires Tenant Admin consent for the <code className="text-gray-300">ActivityFeed.Read</code> permission on the app registration.</p>
          <label className="flex items-start gap-2 text-xs text-gray-400 rounded border border-gray-800 bg-gray-900/40 p-2">
            <input type="checkbox" className="mt-0.5" checked={o3.graph_enrichment} onChange={(e) => setO3({ ...o3, graph_enrichment: e.target.checked })} />
            <span>
              <span className="text-gray-300">Enrich with Microsoft Graph</span> — fetch the actual prompt &amp; response text the audit feed omits, via <code className="text-gray-300">getAllEnterpriseInteractions</code>.
              <span className="block text-[11px] text-gray-500 mt-0.5">Needs the additional <code className="text-gray-300">AiEnterpriseInteraction.Read.All</code> application permission (admin consent) and an active Copilot license. Without it, ingestion falls back to metadata-only.</span>
            </span>
          </label>
          <div className="flex items-center gap-3 flex-wrap">
            <label className="flex items-center gap-1.5 text-xs text-gray-400">
              <input type="checkbox" checked={o3.enabled} onChange={(e) => setO3({ ...o3, enabled: e.target.checked })} /> Enabled (poll every 60s)
            </label>
            <button onClick={() => runTest("o365", { tenant_id: o3.tenant_id, client_id: o3.client_id, client_secret: o3.client_secret, graph_enrichment: o3.graph_enrichment })}
              className="px-3 py-1.5 rounded border border-gray-700 bg-gray-800 hover:bg-gray-700 text-xs">Validate OAuth</button>
            <button onClick={() => save("o365", o3.enabled, { tenant_id: o3.tenant_id, client_id: o3.client_id, client_secret: o3.client_secret, graph_enrichment: o3.graph_enrichment })}
              className="px-3 py-1.5 rounded border border-blue-700 bg-blue-950 hover:bg-blue-900 text-blue-200 text-xs">Save</button>
            {saved.o365 && <span className="text-xs text-green-400">saved ✓</span>}
            <TestResult kind="o365" />
          </div>
        </Section>

        {/* Application Insights (KQL) */}
        <Section title="Azure Application Insights (KQL)" subtitle="Pull Copilot Studio and Azure AI Foundry agent telemetry directly from an Application Insights resource via its query REST API.">
          <div className="rounded-md border border-purple-900/60 bg-purple-950/30 px-3 py-2 text-[11px] text-purple-200/90">
            Polls <code className="text-purple-300">POST /v1/apps/&#123;app-id&#125;/query</code> with two built-in KQL queries — one for
            <span className="text-blue-300"> Azure AI Foundry</span> agent traces, one for <span className="text-amber-300"> Copilot Studio</span> events.
            The KQL is maintained in the backend; you only supply the resource + how to authenticate to it.
          </div>

          {/* Application ID — always required, identifies WHICH resource to query */}
          <Field label="Application ID (always required)" value={ai.app_id} onChange={(v) => setAi({ ...ai, app_id: v })} placeholder="e.g. 00000000-0000-0000-0000-000000000000" />
          <p className="text-[11px] text-gray-500">The App Insights resource&apos;s own ID — Portal → your Application Insights → <span className="text-gray-300">Configure ▸ API Access ▸ Application ID</span>. This is what tells the query API which resource to read; it is <span className="text-gray-300">not</span> the Entra app registration&apos;s client ID.</p>

          {/* Authentication — strictly one of the two */}
          <div className="space-y-2">
            <span className="text-[10px] text-gray-500 uppercase tracking-wide">Authentication (pick one)</span>
            <div className="flex gap-2">
              {([["api_key", "API key"], ["entra", "Entra ID app registration"]] as const).map(([m, lbl]) => (
                <button key={m} onClick={() => setAi({ ...ai, auth_method: m })}
                  className={`px-3 py-1.5 rounded border text-xs ${ai.auth_method === m ? "border-blue-600 bg-blue-950 text-blue-200" : "border-gray-700 bg-gray-800 text-gray-400 hover:bg-gray-700"}`}>{lbl}</button>
              ))}
            </div>
          </div>

          {ai.auth_method === "api_key" ? (
            <div className="space-y-1">
              <Field label="API Key (x-api-key)" type="password" value={ai.api_key} onChange={(v) => setAi({ ...ai, api_key: v })} placeholder={aiKeyStored ? "•••••••• stored — leave blank to keep" : "App Insights API access key"} />
              <p className="text-[11px] text-gray-500">Create under <span className="text-gray-300">API Access ▸ Create API key</span> (needs &quot;Read telemetry&quot;). Simplest for a single resource.</p>
            </div>
          ) : (
            <div className="space-y-1">
              <div className="grid grid-cols-3 gap-3">
                <Field label="Tenant ID" value={ai.tenant_id} onChange={(v) => setAi({ ...ai, tenant_id: v })} placeholder="directory (tenant) id" />
                <Field label="Client ID" value={ai.client_id} onChange={(v) => setAi({ ...ai, client_id: v })} placeholder="app registration client id" />
                <Field label="Client Secret" type="password" value={ai.client_secret} onChange={(v) => setAi({ ...ai, client_secret: v })} placeholder={aiSecretStored ? "•••••••• stored" : "client secret value"} />
              </div>
              <p className="text-[11px] text-gray-500">The app registration only <span className="text-gray-300">authorizes</span> the call — grant its service principal the <code className="text-gray-300">Monitoring Reader</code> role on the Application Insights resource above. The Application ID still selects which resource.</p>
            </div>
          )}

          <div className="flex items-center gap-3 flex-wrap">
            <label className="flex items-center gap-1.5 text-xs text-gray-400">
              <input type="checkbox" checked={ai.enabled} onChange={(e) => setAi({ ...ai, enabled: e.target.checked })} /> Enabled (poll every 120s)
            </label>
            <button onClick={() => runTest("appinsights", aiConfig())}
              className="px-3 py-1.5 rounded border border-gray-700 bg-gray-800 hover:bg-gray-700 text-xs">Test Connection</button>
            <button onClick={() => save("appinsights", ai.enabled, aiConfig())}
              className="px-3 py-1.5 rounded border border-blue-700 bg-blue-950 hover:bg-blue-900 text-blue-200 text-xs">Save</button>
            {saved.appinsights && <span className="text-xs text-green-400">saved ✓</span>}
            <TestResult kind="appinsights" />
          </div>
        </Section>

        {state && <p className="text-[10px] text-gray-600 text-center">Secrets are stored write-only and never returned to the browser.</p>}
      </main>
    </div>
  );
}
