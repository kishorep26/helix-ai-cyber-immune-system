import { CheckSite } from "@/components/CheckSite";
import { Page } from "@/components/Page";
import { SETUP_GUIDE } from "@/lib/site";

const STEPS = [
  {
    name: "Name lookup",
    breaks: "The domain has expired, or its DNS records are gone.",
    sees: "Helix finds that the name leads to no server.",
  },
  {
    name: "Connection",
    breaks: "The app is not running, or its host turns visitors away.",
    sees: "Helix is refused or cut off.",
  },
  {
    name: "Security",
    breaks: "The certificate has expired, or belongs to another name.",
    sees: "Helix tests the certificate as a browser does.",
  },
  {
    name: "Waiting",
    breaks: "The host paused the project, a free plan ran out, the app crashed, or its database is down.",
    sees: "Hosts such as Vercel, Render and Supabase often say so in their answer. So can your app's own health page.",
  },
  {
    name: "Reading",
    breaks: "The answer starts but never finishes.",
    sees: "Helix runs out of time while the page is still arriving.",
  },
];

export default function Home() {
  return (
    <Page
      title="Helix: is your site broken, and why?"
      description="Paste an address. Helix tells you whether the site is broken, why, and how it knows. No account, no email."
      path="/"
      home
    >
      <h1>Is your site broken, and&nbsp;why?</h1>
      <CheckSite>
        <div className="below">
          <h2>Opening a page takes five steps. Any of them can break.</h2>
          <p className="measure">
            Helix takes the same steps as a visitor&apos;s browser, times each one, and tells you
            where it went wrong.
          </p>
          <ol className="steps">
            {STEPS.map((step) => (
              <li key={step.name}>
                <h3>{step.name}</h3>
                <p>{step.breaks}</p>
                <p className="small quiet">{step.sees}</p>
              </li>
            ))}
          </ol>
          <div className="pair">
            <section className="stack">
              <h2>What it cannot see</h2>
              <p className="measure">
                Helix looks from one place, at one address, without signing in. It does not notice
                a page that loads with the wrong words on it. When nothing it knows fits the
                failure, it says “not known” and shows you what it saw.
              </p>
            </section>
            <section className="stack">
              <h2>It can keep looking, in your repository</h2>
              <p className="measure">
                This page checks a site once. The same checks can run on a timer in a GitHub
                repository of yours. They open an issue when a site breaks, say why, and close it
                when the site works again. <a href={SETUP_GUIDE}>How to set it up</a>.
              </p>
            </section>
          </div>
        </div>
      </CheckSite>
    </Page>
  );
}
