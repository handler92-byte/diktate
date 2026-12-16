// Where sign-ups go and what counts visits. Filled in only after Menachem's go.
// formAction: the Google Form's .../formResponse URL. While it is empty the page runs in TEST MODE: nothing is sent anywhere.
// entries: the Google Form "entry.NNN" id for each field below. Every question in the form is Short answer and not required.
// Form "Diktate waitlist" in the owner's Google Drive, answers go to the sheet "Diktate waitlist (Responses)".
// goatcounter: the GoatCounter site code (the part before .goatcounter.com). Empty = no counter loaded.
window.DIKTATE_FORM = {
  formAction: "https://docs.google.com/forms/d/e/1FAIpQLSeJSlBi4JK-NmVxuZCPQLdK3AKwaRDSdV5qcWkidOsTcqNJow/formResponse",
  goatcounter: "diktate",
  // trialService: address of the trial service (trial-service/). Empty = the try-it box says it is not on yet.
  trialService: "https://diktate-trial.trial-service.workers.dev",
  entries: {
    name: "entry.739163151",
    email: "entry.660211538",
    phone: "entry.88608067",
    writes: "entry.1828930829",
    uses: "entry.320586509",
    device: "entry.2135390047",
    pay: "entry.193076126",
    consent: "entry.1838822840",
    version: "entry.1235026360",
    src: "entry.394010454"
  }
};
