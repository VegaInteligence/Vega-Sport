"use client";
// Account onboarding gate (VI-178, GitHub #294; docs/COMPTES_SITE.md section 11).
// Renders nothing and loads zero extra JS for signed-out visitors, accounts/sync off,
// already-onboarded accounts, or excluded pages (/connexion, /compte, legal pages).
import { lazy, Suspense } from "react";
import { usePathname } from "next/navigation";
import { useAccount } from "../hooks/useAccount.js";
import { accountSyncOn } from "../services/account-switch.js";
import { shouldShowOnboarding } from "../services/account-onboarding.js";
import { publicPathname } from "../services/route-data.js";

const AccountOnboardingDialog = lazy(() => import("./AccountOnboardingDialog.jsx"));

export default function AccountOnboarding() {
  const account = useAccount();
  const pathname = publicPathname(usePathname());
  const open = shouldShowOnboarding({
    pathname,
    status: account.status,
    isOnboarded: account.isOnboarded,
    syncOn: accountSyncOn(),
  });
  if (!open) return null;
  return (
    <Suspense fallback={null}>
      <AccountOnboardingDialog />
    </Suspense>
  );
}
