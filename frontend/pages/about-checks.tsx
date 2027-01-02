import type { ReactNode } from "react";

import { OptOut } from "@/components/OptOut";
import { Page } from "@/components/Page";
import { Facts, Section } from "@/components/Parts";
import { useAbout } from "@/components/useAbout";
import type { About } from "@/lib/api";
import { place } from "@/lib/explain";
import { REPOSITORY, SETUP_GUIDE, SITE_URL } from "@/lib/site";

/** Takes the room of the real answer, so that nothing moves when it arrives. */
const ASKING = new Proxy({} as About, {
  get: (_, name) => (name === "userAgent" ? `… (+${SITE_URL}/about-checks)` : "…"),
});

const WATCH_KEPT: [string, string] = [
  "A watch",
  "The address of the site, the results for 90 days, the incidents for a year, and the alert channels in encrypted form. Of the private link Helix keeps only a fingerprint, so a lost link cannot be recovered. Everything goes when the watch is deleted, or 30 days after it ends.",
];

export default function AboutTheChecks() {
  const about = useAbout();
  /** What only the running service knows. No number is repeated here from memory. */
  const live = (say: (about: About) => ReactNode) =>
    about === null ? "Helix cannot be reached right now to ask." : say(about ?? ASKING);

  return (
    <Page
      title="About the checks | Helix"
      description="What Helix sends to a site, its limits, what it keeps, and how a site owner can stop it."
      path="/about-checks"
    >
      <h1>About the checks</h1>
      <p className="lead">
        If you found Helix in your server&apos;s log, someone asked it whether your site works. This
        page says exactly what it sends, and how to make it stop.
      </p>

      <noscript>
        <p className="lead">The limits and times on this page need JavaScript to appear.</p>
      </noscript>

      <Section id="sent" title="What Helix sends">
        <Facts
          rows={[
            [
              "Request",
              <>
                <code>GET</code> for one page. It never sends a form, a password or a cookie of
                yours. Cookies that the site itself sets go back to it within the same check, and
                are then thrown away.
              </>,
            ],
            ["Name", live((a) => <code>User-Agent: {a.userAgent}</code>)],
            ["From", live((a) => place(a.region) ?? "The service does not say where it runs.")],
            [
              "Repeats",
              live(
                (a) =>
                  `One more try after ${a.secondsBeforeSecondTry} seconds if the first fails. Up to ${a.maxRedirects} redirects are followed each time.`,
              ),
            ],
            [
              "Time",
              live(
                (a) =>
                  `Helix gives up on a try after ${a.secondsPerTry} seconds, and on the whole check after ${a.secondsInTotal}. Addresses on onrender.com get ${a.secondsInTotalForSleepingSites}, because free services there wake up slowly.`,
              ),
            ],
            ["Size", live((a) => `It reads the first ${a.maxPageKilobytes} KB of a page at most.`)],
            [
              "Elsewhere",
              "If no complete answer comes, Helix also opens a tiny page at Google or Cloudflare, to be sure that its own network works. They are not told which site was checked.",
            ],
            [
              "Where",
              "Public addresses only, on the two standard ports, 80 and 443. It looks for nothing hidden: no private files, no scanning.",
            ],
          ]}
        />
      </Section>

      <Section id="limits" title="Limits">
        <p>
          They keep the service free, and keep anyone from using Helix to bother somebody
          else&apos;s site.
        </p>
        <Facts
          rows={[
            [
              "You",
              live(
                (a) =>
                  `${a.visitorPerTenMinutes} checks in 10 minutes and ${a.visitorPerDay} in 24 hours. People on the same network are counted together.`,
              ),
            ],
            [
              "One site",
              live(
                (a) =>
                  `${a.sitePerTenMinutes} checks in 10 minutes, and ${a.serverPerTenMinutes} for all sites on one server.`,
              ),
            ],
            [
              "One address",
              live(
                (a) =>
                  `Asking for the same address again within ${a.sameResultSeconds} seconds shows the same result, with its time.`,
              ),
            ],
            [
              "At the same time",
              live(
                (a) =>
                  `${a.atOnce} checks for everyone together, ${a.visitorAtOnce} of them for one visitor. Sites on onrender.com can use ${a.sleepingAtOnce}, because they may take long to wake.`,
              ),
            ],
            ["Everyone together", live((a) => `${a.everyonePerDay} checks in 24 hours`)],
          ]}
        />
      </Section>

      {about?.watching && (
        <Section id="watching" title="Watching a site">
          <p>
            A visitor can ask Helix to keep looking at a site and to send a message when it breaks.
            These are the same single requests, only more of them.
          </p>
          <Facts
            rows={[
              [
                "How often",
                "About every half hour. Two checks are 15 to 45 minutes apart. If a check fails, Helix tries once more a few seconds later. If a site took the request and stayed silent, Helix waits up to 90 seconds for it in the next check, because it may have been asleep.",
              ],
              [
                "How many",
                `${about.watching.most} sites at a time for everyone together, and ${about.watching.perSite} watches of one site. A visitor can start ${about.watching.visitorPerDay} in 24 hours.`,
              ],
              [
                "How long",
                "A watch ends after 90 days, unless the person who started it renews it. One without a confirmed channel for alerts can end after 7 days, if all places are taken. That person can also pause a watch. Then Helix does not visit the site.",
              ],
              [
                "robots.txt",
                <>
                  When a watch starts, and once a day after that, Helix also reads this file of the
                  site. A rule that names <code>helix-watcher</code> and does not allow the page
                  ends the watch. Rules for all visitors do not count. A single check does not read
                  the file.
                </>,
              ],
              [
                "Alerts",
                `Through ntfy, Discord or Slack, up to ${about.watching.channelsPerWatch} channels for a watch. A channel gets alerts only after somebody has typed the code that Helix sent there.`,
              ],
              [
                "Public page",
                "Each watch has one, for those who know its address. It shows the name of the site, how it is doing and its incidents, but not the rest of the address. Search engines are asked to leave it out.",
              ],
            ]}
          />
        </Section>
      )}

      <Section id="opt-out" title="Stop Helix visiting your site">
        <p>
          You do not need to contact anyone. Put a plain text file on your site at this address,
          with one line in it:
        </p>
        <code className="cmd">{"https://your-site/.well-known/helix.txt\n\nopt-out"}</code>
        <p>
          Then enter your site here. Helix reads that file and no longer visits this name, or any
          name below it. It asks over https and does not follow redirects, so use the name that
          serves the file itself.
        </p>
        {about?.watching && (
          <p>It also ends every watch of these names, at the next round of checks.</p>
        )}
        {about?.optOutLasts === false && (
          <p>
            For now Helix can forget this when it restarts. Keep the file, and have it read again if
            Helix comes back.
          </p>
        )}
        <OptOut />
        <p>
          To let Helix visit again, change the line to <code>opt-in</code> and have the file read
          once more. Reading the file counts as one of your checks.
        </p>
      </Section>

      <Section id="stored" title="What is kept">
        <Facts
          rows={[
            [
              "A single check",
              live(
                (a) =>
                  `It is shown to you. For ${a.sameResultSeconds} seconds it is also shown to anyone who asks about the same address. Then it is never shown again, and it is deleted when Helix next checks a site.`,
              ),
            ],
            ...(about?.watching ? [WATCH_KEPT] : []),
            [
              "Counting visits",
              "To apply the limits, Helix keeps a scrambled form of your network address, and of the site's name and server address, for 48 hours. They are deleted when Helix next checks a site after that.",
            ],
            ["Sites that opted out", "Their names, so that Helix can stay away."],
            [
              "Service log",
              "Each check, and each reading of an opt-out file, leaves a line with the name of the site, the outcome and the time it took. It does not say who asked. Vercel, which hosts this service, may keep records of its own.",
            ],
            [
              "Never",
              "The content of the page, except for the few words that a result quotes as evidence, cookies, your name or your email. There is no advertising and no visitor tracking.",
            ],
          ]}
        />
      </Section>

      <Section id="run" title="Run it yourself">
        <p>
          The same engine runs without this website. In a GitHub repository of yours it checks your
          sites on a timer and opens an issue when one breaks.{" "}
          <a href={SETUP_GUIDE}>The instructions</a> take about five minutes.
        </p>
        <p>
          It also runs on your own computer, with Python 3.12 or newer. There it can check sites
          inside your own network, if you set <code>allow_private: true</code> for them.
        </p>
        <code className="cmd">
          {`git clone ${REPOSITORY}
cd helix
pip install ./watcher
cp watcher/examples/helix.yml .   # then put your own sites in it
helix check --dry-run`}
        </code>
        <p>
          <a href={`${REPOSITORY}/blob/main/watcher/examples/helix.yml`}>The example file</a> shows
          every setting.
        </p>
      </Section>
    </Page>
  );
}
