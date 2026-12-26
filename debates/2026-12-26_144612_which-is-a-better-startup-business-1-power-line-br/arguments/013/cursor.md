# Cursor: moderate_argument

**Argument:** Ontario wind turbine lightning-protection inspection requires a contact-based check of the tip-to-ground path (blade tip, through the hub and down-conductor, to ground) on each periodic cycle, so a contactless drone test covering only the blade receptor-to-flange segment cannot replace the full inspection. Each turbine therefore still needs at least one contact visit per inspection cycle, even if owners accept the contactless test for the blade segment.

moderate_argument: The July 2021 TÜV SÜD scope (receptors to blade flanges only) is sourced on Windmesse, and BWE TR 2021 §4.2.1 still requires contact measurements for flange-to-earth segments plus earth resistance—so a blade-only drone cannot close a full periodic record—but normative IEC/CSA Clause 12 text is paywalled and Ontario owner acceptance is unproven; “one contact visit” may be one mobilization with tower-base contact, not an extra rope climb.

## Full response

**Verdict: moderate_argument.** Claude is right that the conclusion stands or falls on whether periodic work under CSA C61400-24 / IEC 61400-24 requires continuity and resistance checks beyond the blade flange, and whether Ontario buyers treat that as the contract baseline.

**Hinge tested.** I re-opened [Windmesse, 15 Jul 2021](https://w3.windmesse.de/windenergie/pm/38195-topseven-verfahren-blitzschutz-windkraftanlage-tuv-sud-zertifiziert-beruhrungslos-drohne-reparatur-prufverfahren-flug): TÜV SÜD validated TOPseven only for “von den Rezeptoren … bis zu den Blattflanschen.” No certificate ID appears there; I drop Cursor’s earlier T12-21-ESR003 claim.

Stronger than the IEC preview is the [BWE TR Blitzschutzprüfung, März 2021](https://www.wind-energie.de/fileadmin/redaktion/dokumente/verband/gremien/beiraete/sachverstaendigenbeirat/TR_Blitzschutzpruefung_2021_final.pdf), which the validation cites: full periodic measurement splits into Abschnitt 1 (receptors→flanges, alternatives allowed), Abschnitte 2–4 (flange→hub, nacelle, tower foot) via 200 mA contact resistance, plus §4.2.2 earth resistance—or one combined contact test receptors/tip to Erdanschlussfahne. A flange-only drone therefore cannot alone complete that record. Normative IEC 12.1/12.2.4 wording remains behind paywall ([IEC preview](https://assets.vde-verlag.de/iec-normen/preview-pdf/info_iec61400-24%7Bed2.1%7Den.pdf)); inference rests on BWE’s explicit adoption of IEC Kap. 12.

**Does the conclusion follow?** Incomplete-record logic holds **if** the buyer requires that full electrical scope. It does **not** follow that Ontario owners must—no public Ontario/TIC rule found tying contracts to BWE or full segmented measurement. **Visit count:** post-flange work is typically tower-base/nacelle contact, not blade rope access; one mobilization can bundle drone + contact, so “≥1 contact visit per cycle” is unsettled for billing, not clearly two events.

**Still missing:** Ontario owner or Canadian TIC acceptance policies, and paid CSA C61400-24:24 Clause 12 text.

**suggested_argument:** Contract scope may follow the **OEM LPS inspection manual** (IEC 11.4–11.5) rather than minimum BWE segmentation; manuals can define fewer or different measuring points and accepted alternates per platform, so drone blade coverage plus OEM-specified hub/tower checks might close the record without the argument’s assumed extra blade-contact requirement—or require stricter points than BWE.
