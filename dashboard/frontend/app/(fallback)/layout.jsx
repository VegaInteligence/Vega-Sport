import "../../src/brand-tokens.css";
import "../../src/fonts.css";
import "../../src/theme.css";
import "../../src/styles.css";

export default function FallbackRootLayout({ children }) {
  return (
    <html lang="fr" data-theme="dark" suppressHydrationWarning>
      <body>{children}</body>
    </html>
  );
}
