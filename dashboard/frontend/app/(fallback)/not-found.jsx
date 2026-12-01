"use client";
import Link from "next/link";
export default function FallbackNotFound() {
  return (
    <div className="route-error-shell">
      <div className="route-error-body">
        <main className="route-error">
          <span className="eyebrow">404</span>
          <h1>Page introuvable</h1>
          <Link className="button button-primary" href="/" prefetch={false}>
            Retour à la vue d’ensemble
          </Link>
        </main>
      </div>
    </div>
  );
}
