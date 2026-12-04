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
export interface Target {
  id: string;
  value: string;
  target_type: "ip" | "cidr" | "domain" | "url";
  in_scope: boolean;
}
export interface AuthorizationRecord {
  id: string;
  client_name: string;
  document_reference: string;
  authorized_from: string;
  authorized_to: string;
  allowed_targets: string[];
  status: string;
}
export interface Plugin {
  name: string;
  description: string;
  category: string;
  version: string;
  tags: string[];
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
interface PluginPage {
  items: Plugin[];
}

const json = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export async function signIn(email: string, password: string) {
  const tokens = await request<TokenPair>("/api/v1/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
  sessionStorage.setItem("specter_access_token", tokens.access_token);
  sessionStorage.setItem("specter_refresh_token", tokens.refresh_token);
  return tokens.user;
}

export async function signUp(fullName: string, email: string, password: string) {
  await request<User>("/api/v1/auth/register", {
    method: "POST",
    body: JSON.stringify({ full_name: fullName, email, password }),
  });
  return signIn(email, password);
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

export function useCreateOrganization() {
  const cache = useQueryClient();
  return useMutation({
    mutationFn: (name: string) => request<Organization>("/api/v1/organizations", json({ name })),
    onSuccess: () => cache.invalidateQueries({ queryKey: ["organizations"] }),
  });
}

export function useProjects(organizationId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["projects", organizationId],
    enabled: enabled && Boolean(organizationId),
    queryFn: () => request<Project[]>(`/api/v1/organizations/${organizationId}/projects`),
  });
}

export function useCreateProject(organizationId: string) {
  const cache = useQueryClient();
  return useMutation({
    mutationFn: (body: { name: string; description: string }) =>
      request<Project>(
        `/api/v1/organizations/${organizationId}/projects`,
        json({ ...body, tags: [], client_metadata: {} }),
      ),
    onSuccess: () => cache.invalidateQueries({ queryKey: ["projects", organizationId] }),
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

export function useTargets(projectId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["targets", projectId],
    enabled: enabled && Boolean(projectId),
    queryFn: () => request<Target[]>(`/api/v1/projects/${projectId}/targets`),
  });
}

export function useAuthorizationRecords(projectId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["authorizations", projectId],
    enabled: enabled && Boolean(projectId),
    queryFn: () => request<AuthorizationRecord[]>(`/api/v1/projects/${projectId}/authorization`),
  });
}

export function usePlugins(enabled: boolean) {
  return useQuery({
    queryKey: ["plugins"],
    enabled,
    queryFn: async () => (await request<PluginPage>("/api/v1/plugins")).items,
  });
}

export function useCreateTarget(projectId: string) {
  const cache = useQueryClient();
  return useMutation({
    mutationFn: (body: { value: string; target_type: Target["target_type"] }) =>
      request<Target>(`/api/v1/projects/${projectId}/targets`, json(body)),
    onSuccess: () => cache.invalidateQueries({ queryKey: ["targets", projectId] }),
  });
}

export function useCreateAuthorization(projectId: string) {
  const cache = useQueryClient();
  return useMutation({
    mutationFn: (body: {
      client_name: string;
      document_reference: string;
      authorized_from: string;
      authorized_to: string;
      allowed_targets: string[];
    }) => request<AuthorizationRecord>(`/api/v1/projects/${projectId}/authorization`, json(body)),
    onSuccess: () => cache.invalidateQueries({ queryKey: ["authorizations", projectId] }),
  });
}

export function useTransitionProject(projectId: string) {
  const cache = useQueryClient();
  return useMutation({
    mutationFn: (state: string) =>
      request<Project>(`/api/v1/projects/${projectId}/state`, {
        method: "PATCH",
        body: JSON.stringify({ state }),
      }),
    onSuccess: () => cache.invalidateQueries({ queryKey: ["projects"] }),
  });
}

export function useLaunchScan(projectId: string) {
  const cache = useQueryClient();
  return useMutation({
    mutationFn: async (body: {
      plugin: string;
      plugin_config: Record<string, unknown>;
      target_ids: string[];
    }) => {
      await request(
        `/api/v1/projects/${projectId}/scope-check`,
        json({ target_ids: body.target_ids }),
      );
      return request<Scan>(`/api/v1/projects/${projectId}/scans`, json(body));
    },
    onSuccess: () => cache.invalidateQueries({ queryKey: ["scans", projectId] }),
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
