export type Gender = "male" | "female";
export type AdminRole = "owner" | "sales";
export type CashbackSource = "tier" | "birthday" | "promotion";

export interface Tier {
  id?: number;
  minimum_turnover: string;
  cashback_percent: string;
}

export interface Profile {
  full_name: string;
  phone: string;
  birth_date: string;
  gender: Gender;
  registered_at: string;
  current_balance: string;
  lifetime_turnover: string;
  tier: { minimum_turnover: string; cashback_percent: string };
  tier_progress: TierProgress;
  birthday_cashback_active: boolean;
  birthday_cashback_percent: string;
  birthday_cashback_window_days: number;
  cashback_promotion: CashbackPromotion | null;
  bonus_lifetime_months: number;
  next_expiration: BonusExpiration | null;
  is_owner: boolean;
  admin_role: AdminRole | null;
}

export interface CashbackPromotion {
  title: string;
  percent: string;
  valid_until: string;
}

export interface BonusExpiration {
  amount: string;
  valid_until: string;
}

export interface TierProgress {
  current_tier: Tier;
  next_tier: Tier | null;
  amount_to_next_tier: string;
  progress_percent: string;
  tiers: Tier[];
}

export interface Purchase {
  id: string;
  created_at: string;
  total_amount: string;
  bonus_redeemed: string;
  cashback_percent: string;
  cashback_source: CashbackSource;
  cashback_accrued: string;
}

export interface PurchasePage {
  items: Purchase[];
  next_offset: number | null;
}

export type BonusOperationType = "accrual" | "redemption" | "expiration" | "promotion";

export interface BonusTransaction {
  id: string;
  created_at: string;
  operation_type: BonusOperationType;
  amount: string;
  balance_after: string;
  purchase_id: string | null;
  campaign_title: string | null;
}

export interface BonusTransactionPage {
  items: BonusTransaction[];
  next_offset: number | null;
}

export interface LoyaltyCode {
  code: string;
  expires_at: string;
}
