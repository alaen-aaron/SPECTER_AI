import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { request } from "@/api/client";

export interface User {
  id: string;
  email: string;
  full_name: string | null;
}
export interface Organization {
  id: string;
  name: string;
}
export interface Project {
  id: string;
  organization_id: string;
  name: string;
  description: string | null;
  state: string;
}
export interface Scan {
  id: string;
  plugin: string;
  status: string;
  created_at: string;
  error_message: string | null;
}
export interface Notification {
  id: string;
  title: string;
  message: string;
  event_type: string;
  created_at: string;
  read_at: string | null;
}
interface TokenPair {
  access_token: string;
  refresh_token: string;
  user: User;
}
interface NotificationPage {
  items: Notification[];
  next_offset: number | null;
}
interface ScanPage {
  items: Scan[];
  next_cursor: string | null;
}

export async function signIn(email: string, password: string) {
  const tokens = await request<TokenPair>("/api/v1/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
  sessionStorage.setItem("specter_access_token", tokens.access_token);
  sessionStorage.setItem("specter_refresh_token", tokens.refresh_token);
  return tokens.user;
}

export function useCurrentUser(enabled: boolean) {
  return useQuery({
    queryKey: ["current-user"],
    enabled,
    queryFn: () => request<User>("/api/v1/auth/me"),
  });
}

export function signOut() {
  const refresh = sessionStorage.getItem("specter_refresh_token");
  sessionStorage.removeItem("specter_access_token");
  sessionStorage.removeItem("specter_refresh_token");
  if (refresh)
    void request<void>("/api/v1/auth/logout", {
      method: "POST",
      body: JSON.stringify({ refresh_token: refresh }),
    }).catch(() => undefined);
}

export function useOrganizations(enabled: boolean) {
  return useQuery({
    queryKey: ["organizations"],
    enabled,
    queryFn: () => request<Organization[]>("/api/v1/organizations"),
  });
}

export function useProjects(organizationId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["projects", organizationId],
    enabled: enabled && Boolean(organizationId),
    queryFn: () => request<Project[]>(`/api/v1/organizations/${organizationId}/projects`),
  });
}

export function useScans(projectId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["scans", projectId],
    enabled: enabled && Boolean(projectId),
    refetchInterval: enabled ? 10000 : false,
    queryFn: () => request<ScanPage>(`/api/v1/projects/${projectId}/scans`),
  });
}

export function useNotifications(projectId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["notifications", projectId],
    enabled: enabled && Boolean(projectId),
    refetchInterval: enabled ? 15000 : false,
    queryFn: () => request<NotificationPage>(`/api/v1/projects/${projectId}/notifications`),
  });
}

export function useMarkNotificationRead(projectId: string) {
  const cache = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      request<Notification>(`/api/v1/projects/${projectId}/notifications/${id}/read`, {
        method: "POST",
      }),
    onSuccess: () => cache.invalidateQueries({ queryKey: ["notifications", projectId] }),
  });
}
