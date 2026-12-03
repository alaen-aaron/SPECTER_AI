import { createBrowserRouter } from "react-router-dom";
import { HealthPage } from "@/pages/HealthPage";
import { WorkspacePage } from "@/pages/WorkspacePage";

export const router = createBrowserRouter([
  { path: "/", element: <WorkspacePage /> },
  { path: "/health", element: <HealthPage /> },
]);
