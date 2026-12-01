// Server-only 8-language legal chrome, metadata & executive summaries (#111 / VI-62).
// Imported ONLY by server components (LegalPage.jsx and app/{confidentialite,conditions-utilisation,conditions-generales-de-vente}/page.jsx):
// 0 bytes added to client JS chunks.
import { DEFAULT_LANGUAGE, localeOf, normalizeLanguage } from "./config.js";

const CHROME = Object.freeze({
  fr: {
    updatedOn: "Mise à jour le",
    provisional: "Version provisoire : les champs entre crochets restent à compléter.",
    inBrief: "En bref",
    referenceNotice: "",
  },
  en: {
    updatedOn: "Updated on",
    provisional: "Provisional version: bracketed fields remain to be completed.",
    inBrief: "In brief",
    referenceNotice:
      "Key points are summarized above in English. The legally binding text under French law appears below in French.",
  },
  es: {
    updatedOn: "Actualizado el",
    provisional: "Versión provisional: los campos entre corchetes quedan por completar.",
    inBrief: "En resumen",
    referenceNotice:
      "Los puntos clave se resumen arriba en español. El texto jurídicamente vinculante conforme al derecho francés figura abajo en francés.",
  },
  de: {
    updatedOn: "Aktualisiert am",
    provisional: "Vorläufige Fassung: Felder in eckigen Klammern sind noch zu ergänzen.",
    inBrief: "Kurzfassung",
    referenceNotice:
      "Die wichtigsten Punkte sind oben auf Deutsch zusammengefasst. Der nach französischem Recht verbindliche Wortlaut steht unten auf Französisch.",
  },
  it: {
    updatedOn: "Aggiornato il",
    provisional: "Versione provvisoria: i campi tra parentesi quadre restano da completare.",
    inBrief: "In breve",
    referenceNotice:
      "I punti principali sono riassunti sopra in italiano. Il testo legalmente vincolante secondo il diritto francese è riportato di seguito in francese.",
  },
  nl: {
    updatedOn: "Bijgewerkt op",
    provisional: "Voorlopige versie: velden tussen vierkante haken moeten nog worden ingevuld.",
    inBrief: "In het kort",
    referenceNotice:
      "De kernpunten zijn hierboven in het Nederlands samengevat. De juridisch bindende tekst naar Frans recht staat hieronder in het Frans.",
  },
  pt: {
    updatedOn: "Atualizado em",
    provisional: "Versão provisória: os campos entre colchetes ainda precisam ser preenchidos.",
    inBrief: "Em resumo",
    referenceNotice:
      "Os pontos principais estão resumidos acima em português. O texto juridicamente vinculante sob a lei francesa aparece abaixo em francês.",
  },
  ru: {
    updatedOn: "Обновлено",
    provisional: "Предварительная версия: поля в квадратных скобках ещё предстоит заполнить.",
    inBrief: "Кратко",
    referenceNotice:
      "Основные положения кратко изложены выше на русском языке. Юридически обязывающий текст по праву Франции приведён ниже на французском языке.",
  },
});

const PAGES = Object.freeze({
  "/confidentialite": {
    en: {
      title: "Privacy",
      description:
        "How Vega Sport processes data with or without an account, Google sign-in, service providers, cookies, account deletion and your rights.",
      intro: "This page explains what data Vega Sport processes and how you can manage it.",
      facts: [
        ["Without an account", "Your choices stay in your browser."],
        ["With an account", "Email and password on Neon Auth; preferences and lists on AWS."],
        ["Google sign-in", "Your Google data is used solely to create your account and sign you in."],
        ["Deletion", "From “My account”, with immediate effect."],
      ],
    },
    es: {
      title: "Privacidad",
      description:
        "Qué datos trata Vega Sport con o sin cuenta, el inicio de sesión con Google, proveedores, cookies, eliminación de cuenta y tus derechos.",
      intro: "Esta página explica qué datos trata Vega Sport y cómo puedes ejercer tus derechos.",
      facts: [
        ["Sin cuenta", "Tus preferencias permanecen en tu navegador."],
        ["Con cuenta", "Correo y contraseña en Neon Auth; preferencias y listas en AWS."],
        ["Inicio con Google", "Tus datos de Google se usan únicamente para crear tu cuenta e iniciar sesión."],
        ["Eliminación", "Desde «Mi cuenta», con efecto inmediato."],
      ],
    },
    de: {
      title: "Datenschutz",
      description:
        "Welche Daten Vega Sport mit oder ohne Konto verarbeitet, Google-Anmeldung, Dienstleister, Cookies, Kontolöschung und Ihre Rechte.",
      intro: "Diese Seite erklärt, welche Daten Vega Sport verarbeitet und wie Sie darüber verfügen können.",
      facts: [
        ["Ohne Konto", "Ihre Einstellungen bleiben in Ihrem Browser."],
        ["Mit Konto", "E-Mail und Passwort bei Neon Auth; Einstellungen und Listen bei AWS."],
        ["Google-Anmeldung", "Ihre Google-Daten dienen ausschließlich der Kontoerstellung und Anmeldung."],
        ["Löschung", "Über „Mein Konto“, mit sofortiger Wirkung."],
      ],
    },
    it: {
      title: "Privacy",
      description:
        "Quali dati tratta Vega Sport con o senza account, accesso con Google, fornitori, cookie, eliminazione dell’account e i tuoi diritti.",
      intro: "Questa pagina spiega quali dati tratta Vega Sport e come puoi gestirli.",
      facts: [
        ["Senza account", "Le tue scelte restano nel tuo browser."],
        ["Con account", "Email e password su Neon Auth; preferenze e liste su AWS."],
        ["Accesso Google", "I dati Google servono unicamente a creare l’account e ad accedere."],
        ["Eliminazione", "Da «Il mio account», con effetto immediato."],
      ],
    },
    nl: {
      title: "Privacy",
      description:
        "Welke gegevens Vega Sport verwerkt met of zonder account, inloggen met Google, leveranciers, cookies, accountverwijdering en jouw rechten.",
      intro: "Deze pagina legt uit welke gegevens Vega Sport verwerkt en hoe je daar controle over houdt.",
      facts: [
        ["Zonder account", "Jouw keuzes blijven in je browser."],
        ["Met account", "E-mail en wachtwoord bij Neon Auth; voorkeuren en lijsten bij AWS."],
        ["Inloggen met Google", "Je Google-gegevens worden uitsluitend gebruikt voor aanmaken en inloggen."],
        ["Verwijderen", "Via “Mijn account”, met onmiddellijk effect."],
      ],
    },
    pt: {
      title: "Privacidade",
      description:
        "Quais dados a Vega Sport trata com ou sem conta, login com Google, fornecedores, cookies, exclusão de conta e seus direitos.",
      intro: "Esta página explica quais dados a Vega Sport trata e como você pode gerenciá-los.",
      facts: [
        ["Sem conta", "Suas escolhas permanecem no seu navegador."],
        ["Com conta", "E-mail e senha no Neon Auth; preferências e listas na AWS."],
        ["Login com Google", "Seus dados do Google servem apenas para criar sua conta e fazer login."],
        ["Exclusão", "Em “Minha conta”, com efeito imediato."],
      ],
    },
    ru: {
      title: "Конфиденциальность",
      description:
        "Какие данные обрабатывает Vega Sport с аккаунтом и без него, вход через Google, провайдеры, файлы cookie, удаление аккаунта и ваши права.",
      intro: "На этой странице объясняется, какие данные обрабатывает Vega Sport и как вы можете ими управлять.",
      facts: [
        ["Без аккаунта", "Ваши настройки сохраняются только в браузере."],
        ["С аккаунтом", "Почта и пароль в Neon Auth; настройки и списки в AWS."],
        ["Вход через Google", "Данные Google используются только для создания аккаунта и входа."],
        ["Удаление", "В разделе «Мой аккаунт», вступает в силу немедленно."],
      ],
    },
  },
  "/conditions-utilisation": {
    en: {
      title: "Terms of use",
      description:
        "Vega Sport terms of use: service scope, accounts, free access, data, grades and forecasts, sources, intellectual property and liability.",
      facts: [
        ["Free", "The entire site is free, with or without an account."],
        ["Informational", "Grades, probabilities and forecasts are provided for information only, without warranty."],
        ["Account", "Optional, deletable at any time from “My account”."],
      ],
    },
    es: {
      title: "Condiciones de uso",
      description:
        "Condiciones de uso de Vega Sport: el servicio, la cuenta, gratuidad, datos, notas y pronósticos, fuentes, propiedad intelectual y responsabilidad.",
      facts: [
        ["Gratis", "Todo el sitio es gratuito, con o sin cuenta."],
        ["Informativo", "Las notas, probabilidades y pronósticos se ofrecen a título informativo, sin garantía."],
        ["Cuenta", "Opcional, eliminable en cualquier momento desde «Mi cuenta»."],
      ],
    },
    de: {
      title: "Nutzungsbedingungen",
      description:
        "Nutzungsbedingungen von Vega Sport: Dienst, Konto, kostenlose Nutzung, Daten, Noten und Prognosen, Quellen, Urheberrecht und Haftung.",
      facts: [
        ["Kostenlos", "Die gesamte Website ist kostenlos, mit oder ohne Konto."],
        ["Hinweise", "Noten, Wahrscheinlichkeiten und Prognosen dienen nur zur Information, ohne Gewähr."],
        ["Konto", "Optional und jederzeit unter „Mein Konto“ löschbar."],
      ],
    },
    it: {
      title: "Condizioni d’uso",
      description:
        "Condizioni d’uso di Vega Sport: servizio, account, gratuità, dati, voti e pronostici, fonti, proprietà intellettuale e responsabilità.",
      facts: [
        ["Gratuito", "L’intero sito è gratuito, con o senza account."],
        ["Informazioni", "Voti, probabilità e pronostici sono forniti a scopo informativo, senza garanzia."],
        ["Account", "Facoltativo, eliminabile in qualsiasi momento da «Il mio account»."],
      ],
    },
    nl: {
      title: "Gebruiksvoorwaarden",
      description:
        "Gebruiksvoorwaarden van Vega Sport: de dienst, account, gratis gebruik, gegevens, cijfers en prognoses, bronnen, intellectueel eigendom en aansprakelijkheid.",
      facts: [
        ["Gratis", "De volledige site is gratis, met of zonder account."],
        ["Informatief", "Cijfers, kansen en prognoses zijn uitsluitend informatief, zonder garantie."],
        ["Account", "Optioneel en op elk moment verwijderbaar via “Mijn account”."],
      ],
    },
    pt: {
      title: "Termos de uso",
      description:
        "Termos de uso da Vega Sport: serviço, conta, gratuidade, dados, notas e previsões, fontes, propriedade intelectual e responsabilidade.",
      facts: [
        ["Gratuito", "Todo o site é gratuito, com ou sem conta."],
        ["Informativo", "Notas, probabilidades e previsões são fornecidas apenas para informação, sem garantia."],
        ["Conta", "Opcional, podendo ser excluída a qualquer momento em “Minha conta”."],
      ],
    },
    ru: {
      title: "Условия использования",
      description:
        "Условия использования Vega Sport: сервис, аккаунт, бесплатный доступ, данные, оценки и прогнозы, источники, интеллектуальная собственность и ответственность.",
      facts: [
        ["Бесплатно", "Весь сайт бесплатный — как с аккаунтом, так и без него."],
        ["Справочно", "Оценки, вероятности и прогнозы носят информационный характер без гарантий."],
        ["Аккаунт", "Необязателен и может быть удалён в любой момент в разделе «Мой аккаунт»."],
      ],
    },
  },
  "/conditions-generales-de-vente": {
    en: {
      title: "Terms of sale",
      description:
        "Terms of sale for Vega Sport paid subscriptions: plans and pricing, sign-up, Stripe payments, renewal, cancellation, withdrawal right and mediation.",
      intro: "These terms govern the sale of paid Vega Sport subscriptions, monthly or annual.",
      facts: [
        ["Not open yet", "No paid subscription is offered today."],
        ["No commitment", "Cancel any time from “My account”."],
        ["14 days", "Right of withdrawal after subscribing, with no reason required."],
        ["Payment", "By card via Stripe at each billing cycle."],
      ],
    },
    es: {
      title: "Condiciones de venta",
      description:
        "Condiciones de venta de las suscripciones de Vega Sport: planes, precios, pago con Stripe, renovación, cancelación, desistimiento y mediación.",
      intro: "Estas condiciones rigen la venta de las suscripciones de pago de Vega Sport, mensuales o anuales.",
      facts: [
        ["Aún no disponible", "Actualmente no se ofrece ninguna suscripción de pago."],
        ["Sin permanencia", "Cancelable en cualquier momento desde «Mi cuenta»."],
        ["14 días", "Derecho de desistimiento tras la suscripción, sin motivo."],
        ["Pago", "Con tarjeta, mediante Stripe, en cada renovación."],
      ],
    },
    de: {
      title: "Verkaufsbedingungen",
      description:
        "Verkaufsbedingungen für kostenpflichtige Vega-Sport-Abos: Tarife, Preise, Stripe-Zahlung, Verlängerung, Kündigung, Widerruf und Schlichtung.",
      intro: "Diese Bedingungen regeln den Verkauf kostenpflichtiger Vega-Sport-Abonnements (monatlich oder jährlich).",
      facts: [
        ["Noch nicht offen", "Derzeit wird kein kostenpflichtiges Abo angeboten."],
        ["Keine Bindung", "Jederzeit unter „Mein Konto“ kündbar."],
        ["14 Tage", "Widerrufsrecht nach Abschluss ohne Angabe von Gründen."],
        ["Zahlung", "Per Karte über Stripe zu jedem Abrechnungszeitraum."],
      ],
    },
    it: {
      title: "Condizioni di vendita",
      description:
        "Condizioni di vendita degli abbonamenti Vega Sport: piani, prezzi, pagamento con Stripe, rinnovo, disdetta, recesso e mediazione.",
      intro: "Queste condizioni regolano la vendita degli abbonamenti a pagamento di Vega Sport, mensili o annuali.",
      facts: [
        ["Non ancora attivo", "Oggi non è proposto alcun abbonamento a pagamento."],
        ["Senza vincoli", "Disdicibile in qualsiasi momento da «Il mio account»."],
        ["14 giorni", "Diritto di recesso dopo la sottoscrizione, senza motivo."],
        ["Pagamento", "Con carta tramite Stripe a ogni scadenza."],
      ],
    },
    nl: {
      title: "Verkoopvoorwaarden",
      description:
        "Verkoopvoorwaarden van betaalde Vega Sport-abonnementen: pakketten, prijzen, Stripe-betaling, verlenging, opzegging, herroeping en bemiddeling.",
      intro: "Deze voorwaarden regelen de verkoop van betaalde Vega Sport-abonnementen, per maand of per jaar.",
      facts: [
        ["Nog niet actief", "Momenteel wordt geen betaald abonnement aangeboden."],
        ["Vrijblijvend", "Op elk moment opzegbaar via “Mijn account”."],
        ["14 dagen", "Herroepingsrecht na afsluiten, zonder opgaaf van reden."],
        ["Betaling", "Per kaart via Stripe bij elke termijn."],
      ],
    },
    pt: {
      title: "Termos de venda",
      description:
        "Termos de venda das assinaturas pagas da Vega Sport: planos, preços, pagamento com Stripe, renovação, cancelamento, arrependimento e mediação.",
      intro: "Estes termos regem a venda das assinaturas pagas da Vega Sport, mensais ou anuais.",
      facts: [
        ["Ainda não disponível", "Nenhuma assinatura paga é oferecida atualmente."],
        ["Sem fidelidade", "Cancelável a qualquer momento em “Minha conta”."],
        ["14 dias", "Direito de arrependimento após a assinatura, sem justificativa."],
        ["Pagamento", "Por cartão via Stripe a cada renovação."],
      ],
    },
    ru: {
      title: "Условия продажи",
      description:
        "Условия продажи платных подписок Vega Sport: тарифы и цены, оформление, оплата через Stripe, продление, отмена, право на отказ и медиация.",
      intro: "Эти условия регулируют продажу платных подписок Vega Sport с помесячной или годовой оплатой.",
      facts: [
        ["Пока не открыто", "На данный момент платные подписки не предлагаются."],
        ["Без обязательств", "Отмена в любой момент в разделе «Мой аккаунт»."],
        ["14 дней", "Право на отказ после оформления без указания причины."],
        ["Оплата", "Банковской картой через Stripe в каждом платёжном периоде."],
      ],
    },
  },
});

const SIBLING_TITLES = Object.freeze({
  "/confidentialite/": {
    fr: "Confidentialité",
    en: "Privacy",
    es: "Privacidad",
    de: "Datenschutz",
    it: "Privacy",
    nl: "Privacy",
    pt: "Privacidade",
    ru: "Конфиденциальность",
  },
  "/conditions-utilisation/": {
    fr: "Conditions d’utilisation",
    en: "Terms of use",
    es: "Condiciones de uso",
    de: "Nutzungsbedingungen",
    it: "Condizioni d’uso",
    nl: "Gebruiksvoorwaarden",
    pt: "Termos de uso",
    ru: "Условия использования",
  },
  "/conditions-generales-de-vente/": {
    fr: "Conditions générales de vente",
    en: "Terms of sale",
    es: "Condiciones de venta",
    de: "Verkaufsbedingungen",
    it: "Condizioni di vendita",
    nl: "Verkoopvoorwaarden",
    pt: "Termos de venda",
    ru: "Условия продажи",
  },
});

export function legalChrome(lang = DEFAULT_LANGUAGE) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  return CHROME[code] || CHROME.fr;
}

export function legalPageCopy(path, lang = DEFAULT_LANGUAGE) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  if (code === "fr") return null;
  return PAGES[path]?.[code] || null;
}

export function legalSiblingTitle(path, fallback, lang = DEFAULT_LANGUAGE) {
  const code = normalizeLanguage(lang) || DEFAULT_LANGUAGE;
  return SIBLING_TITLES[path]?.[code] || fallback;
}

export function formatLegalDate(iso, lang = DEFAULT_LANGUAGE) {
  const locale = localeOf(lang);
  return new Intl.DateTimeFormat(locale, {
    day: "numeric",
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  })
    .format(new Date(`${iso}T00:00:00Z`))
    .replace(/[\u00a0\u2009\u202f]/g, " ");
}
