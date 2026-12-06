import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";

import ApiDocsPage from "@/app/(workspace)/api-docs/page";

it("列出院方會用到的 3 支 API 路徑", () => {
  // Act
  const html = renderToStaticMarkup(<ApiDocsPage />);

  // Assert
  expect(html).toContain("/api/v1/wards/{ward_code}/bed-board");
  expect(html).toContain("/api/v1/wards</code>");
  expect(html).toContain("/api/v1/patients/{patient_key}/audits");
});

it("不列出手動執行稽核的 POST API", () => {
  // Act
  const html = renderToStaticMarkup(<ApiDocsPage />);

  // Assert
  expect(html).not.toContain("POST");
  expect(html).not.toContain("/runs");
});
