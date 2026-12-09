import { useMutation, useQueryClient } from "@tanstack/react-query";

import { api } from "../../../shared/api/client";
import { loyaltyKeys } from "../../loyalty/api/queryKeys";
import type { Tier } from "../../loyalty/model/types";
import type {
  Administrator,
  Campaign,
  CampaignInput,
  CampaignLateDelivery,
  CampaignPhoto,
  CampaignPreview,
  CampaignUpdateInput,
  SaleInput,
  SalePreview,
  SalePreviewInput,
  SaleRecord,
  TierRuleInput,
} from "../model/types";
import { adminKeys } from "./queryKeys";

export function useUpdateTiersMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (rules: TierRuleInput[]) => api.put<Tier[]>("/admin/tiers", { rules }),
    onSuccess: async (tiers) => {
      queryClient.setQueryData(adminKeys.tiers, tiers);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: loyaltyKeys.profile }),
        queryClient.invalidateQueries({ queryKey: adminKeys.stats }),
      ]);
    },
  });
}

export function useAddAdministratorMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (telegramUserId: number) =>
      api.post<Administrator>("/admin/administrators", { telegram_user_id: telegramUserId }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: adminKeys.administrators }),
  });
}

export function useSalePreviewMutation() {
  return useMutation({
    mutationFn: (payload: SalePreviewInput) =>
      api.post<SalePreview>("/admin/purchases/preview", payload),
  });
}

export function useRecordSaleMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: SaleInput) => api.post<SaleRecord>("/admin/purchases", payload),
    onSuccess: async () => {
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: loyaltyKeys.all }),
        queryClient.invalidateQueries({ queryKey: adminKeys.stats }),
        queryClient.invalidateQueries({ queryKey: adminKeys.customers }),
      ]);
    },
  });
}

export function useCampaignPreviewMutation() {
  return useMutation({
    mutationFn: (payload: CampaignInput) =>
      api.post<CampaignPreview>("/admin/campaigns/preview", payload),
  });
}

export function useCampaignUpdatePreviewMutation() {
  return useMutation({
    mutationFn: ({ campaignId, payload }: { campaignId: string; payload: CampaignUpdateInput }) =>
      api.post<CampaignPreview>(`/admin/campaigns/${campaignId}/preview`, payload),
  });
}

export function useCreateCampaignMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (payload: CampaignInput) => api.post<Campaign>("/admin/campaigns", payload),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: adminKeys.campaigns }),
  });
}

export function useUpdateCampaignMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ campaignId, payload }: { campaignId: string; payload: CampaignUpdateInput }) =>
      api.put<Campaign>(`/admin/campaigns/${campaignId}`, payload),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: adminKeys.campaigns }),
  });
}

export function useSendCampaignToLateRecipientsMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (campaignId: string) =>
      api.post<CampaignLateDelivery>(`/admin/campaigns/${campaignId}/late-recipients`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: adminKeys.campaigns }),
  });
}

export function useCancelCampaignMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (campaignId: string) => api.post<Campaign>(`/admin/campaigns/${campaignId}/cancel`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: adminKeys.campaigns }),
  });
}

export function useStopCampaignCashbackMutation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (campaignId: string) =>
      api.post<Campaign>(`/admin/campaigns/${campaignId}/stop-cashback`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: adminKeys.campaigns }),
  });
}

export function useUploadCampaignPhotoMutation() {
  return useMutation({
    mutationFn: (imageBase64: string) =>
      api.post<CampaignPhoto>("/admin/campaigns/photo", { image_base64: imageBase64 }),
  });
}
