import type { Metadata } from "next";

import { ApiDocsIntro } from "@/components/api-docs/ApiDocsIntro";
import { API_ENDPOINTS } from "@/components/api-docs/apiEndpoints";
import { EndpointSection } from "@/components/api-docs/EndpointSection";

export const metadata: Metadata = {
  title: "API 說明｜護理稽核系統",
};

/** 給院方護理系統串接用的 API 說明（靜態內容）。 */
export default function ApiDocsPage() {
  return (
    <div className="mx-auto flex max-w-5xl flex-col gap-6 px-4 pt-4 pb-8">
      <header className="flex flex-col gap-1">
        <h1 className="text-large-title">API 說明</h1>
        <p className="text-body text-ink-secondary">
          院方護理系統顯示稽核結果時會用到的 {API_ENDPOINTS.length} 支 API。
        </p>
      </header>
      <ApiDocsIntro />
      {API_ENDPOINTS.map((endpoint, index) => (
        <EndpointSection
          key={endpoint.id}
          endpoint={endpoint}
          index={index + 1}
        />
      ))}
    </div>
  );
}
