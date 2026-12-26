# Amamio Farm Products — Inventory & Sales System

Follows every product through the production site, from the **receiving
area** through **inspection & cleaning**, **production**, **packing** and
**dispatch**, through to **sales on each platform**. At any moment it can say
how many items or kilos there are, how many were damaged or unusable, where
they are, and who handled them.

Built with **Flask** and **JSON-file storage** (one file per table under
`data/`). It needs no database server and no internet. The storage is
declared as a real relational schema and exports to MySQL with one command;
see [Moving to MySQL](#moving-to-mysql).

## Quick start

```bash
pip install -r requirements.txt
python run.py
```

Open <http://localhost:5000> and sign in with a demo account. Demo data is
created on first run. To start over, delete the `data/` folder.

**Coming from an earlier version?** See
[Upgrading an existing data folder](#upgrading-an-existing-data-folder).

### Demo logins (username / password)

| Role | Login | Does |
|------|-------|------|
| Super Admin | `superadmin` / `super123` | Everything, plus users, roles and the MySQL export |
| Admin | `admin` / `admin123` | Approvals, reports, oversight of every module |
| Receiving Team Head | `receiving` / `recv123` | Records deliveries, prints QR labels, logs honey containers, inspection |
| Production Team Head | `production` / `prod123` | Inspection & cleaning, honey QC, recipes, batch records, releasing packing stock, cleaning checks |
| Packing Team Head | `packing` / `pack123` | Packing & dispatch, packing requests and stock, teams, monitor |
| Packing Team Member | `packer1` / `member123` (also `packer2`) | Records packing for their own team, asks for its stock, disbursement and courier hand-over |
| Assets Maintenance Head | `assets` / `assets123` | Equipment and supplies in/out, maintenance, sanitation, pest control |
| Finance Admin | `finance` / `finance123` | Supplier ledger and payments, payments due, expenses, batch costs, material prices; views cash & bank accounts |
| Customer Service Admin | `service` / `service123` | Customers, sales orders (payments, returns), deliveries |
| Sales Marketing Admin | `marketing` / `market123` | Marketplace sales uploads and reports, stock release requests |

The Admin and Super Admin oversee everything. The three function admins
(Finance, Customer Service, Sales Marketing) are role-based: each sees only
the pages of its own job, and the server refuses the rest.

**Change these passwords before real use** (Users → Reset password). The
sign-in page lists them on this computer only, and each one only until its
password is changed. A reset, or disabling an account, signs that person out
everywhere. User names are the same in capitals and small letters, and two
accounts can't have the same full name (forms are signed by name).

### Starting it

* **One program per data folder.** A second start stops with "Amamio is
  already running". A production server is fine with one worker process and
  several threads (`gunicorn -w 1 --threads 8 app:app`).
* The key that signs the sessions is made at the first start
  (`data/secret.key`, git-ignored), unless `AMAMIO_SECRET_KEY` is set.
* A data file that can't be read stops the page with a message. It is never
  taken for an empty one, so nothing is saved over it. When `users.json` is
  gone but other records are there, the system does not start: put it back
  from a backup.

---

## How the screens work: one thing at a time

* **Home** shows only what *your* role does, as a few large task cards, each
  with a count when something is waiting, plus a short "Waiting for you"
  list.
* **Every transaction is a step-by-step flow.** Each screen asks one
  question, with *Back* and *Next*, and you check everything on a final
  screen before saving. A mistake is caught on the step where it happens.
* **Every record has its own page.** It shows where the record is in the
  flow and the *one* next action (e.g. "Inspect this box", "Disburse or hand
  to the courier").
* **Paper forms print as they look on paper.** Each of the client's paper
  forms has a printable copy, filled in from the system.
* The sidebar only lists what your role can open. The general menu shows
  Purchasing, Finance, Production & Packing, Costing and Stock; the other
  groups are parked in `security.NAV_HIDDEN` and still open by address.
* **"What's next" on every page:** a strip at the top says who does what
  next. On a record (delivery, box, honey container, batch, purchase request
  or order, packing request, packing run, sales order) it follows the
  record's status, names the role that can do the step, and links to the page
  when you may open it. Where the page has a highlighted next-action box, the
  box says it instead. The rules are in `next_step.py`.
* **"About this page" notes (for demos):** every page opens with a short
  note on what it is for, who uses it, how it fits the flow, and which paper
  form it replaces. Fold a note with its arrow (remembered per page), or hide
  them all with *Hide these notes on every page*. Turn them back on from the
  sun / moon menu → *Page notes*; the same switch hides "What's next". The
  wording lives in `page_notes.py`, and `smoke_test.py` fails if a page has
  no note or does not say what is next.
* **Light or dark:** the sun / moon button in the top bar switches between
  *Light*, *Dark* and *Match my device*. The choice is saved per user, so it
  follows you to any computer or phone. Both themes come from the same
  colour tokens in `static/css/style.css` (`:root` for dark,
  `:root[data-theme="light"]` for light). Chart colours were checked for
  colour-blind separation on each theme's card colour.

---

## Module 1: Receiving area, then inspection & cleaning

**Part 1: receiving** (Receiving Team Head, *Receiving Area → Receive a
delivery*). The steps are: who delivered it → delivery documents (PO / DR
no.) → what arrived (each item, how much is in each box, how many boxes,
plus optional lot no., expiry, packaging condition and temperature) → check
and save.

* Items are counted the way they arrive: ginger by the kilo, lemon by the
  piece, bottles by the unit.
* Each box gets a **QR label**. The QR code carries the box code, item,
  quantity, lot, expiry, delivery reference, date and supplier, so anyone
  who scans it sees the details even without the system.
* Saving **notifies the production team** that boxes are waiting at the
  Receiving Area.
* Nothing joins stock yet.

**Part 2: inspection.** Received items are checked in one of three lanes,
each with its own method:

| Lane | What goes there | How it is checked |
|---|---|---|
| **Raw Material Inspection** | Ginger, lemon, calamansi, turmeric, cacao, coffee, banana chips… (category *raw*) | Clean the content → count → the full 11-point *Incoming Material Inspection Checklist* (AFP-WH-FRM-002) → lab test if done → decision |
| **Packaging & Supplies Check** | Jars, bottles, seals, pouches, labels, boxes, tape; cleaning and production supplies; office supplies | Count → a 9-point checklist: identity, quantity, packaging, cleanliness, **defects** (cracks, chips, leaks, caps fit), pests, lot, expiry for chemicals, food-grade certificate → decision. No cleaning step, odor, temperature or lab test |
| **Honey Inspection** | Honey containers (Module 2) | Moisture %, appearance, PASS / FAILED, then allocation to products |

A box goes to its lane by its item's category. The packaging & supplies
checklist is a **draft based on AFP-WH-FRM-002** for the client's QA to
confirm; its points are in `services.SUPPLY_INSPECTION_POINTS`. Each lane
lists its waiting boxes, boxes on hold and recent checks. Open a box (or
scan its label) to inspect it.

* *Count what you found* splits the box into **usable**, **can't be used**
  and **damaged**, with a live tally against the label.
  What is missing from the amount declared is written down as short.
* Every checklist point is Pass, Fail or N/A. A box that fails any point
  can't be accepted.
* The decision is **Accepted**, **Rejected** or **Hold**:
  * **Accepted:** only the *usable* quantity joins stock and the box moves to
    the Storage Area. A box with nothing usable, or past its expiry date, can't
    be accepted. "Can't be used" and "damaged" go to the damage ledger
    with their reasons.
  * **Rejected:** nothing joins stock.
  * **Hold:** pending a test, document or QA decision. Nothing moves until
    someone decides Accept or Reject on the box's page.

Each box keeps its location (Receiving → Storage → Production Area →
Consumed). **Receiving Area → Inspection report** prints the client's *Raw
Materials Receiving and Inspection Report* for any date range.

**Batch numbers.** Every item received gets a batch no. made by the
system, **ITEM-YEAR-MONTH-NNN**, e.g. `GINGER-2026-11-001`. The number runs
per item and month. All boxes of an item in one delivery share it, and the
next delivery of that item gets the next number. A supplier's own lot no.,
if one is written, is kept beside it. The batch no. is on the QR label, the
box page, the receiving report, the inspection checklist and the hold
report. The receive form's preview shows it before anything is saved.

**Date marking** on the inspection checklist is picked on calendars:
manufactured and expiry / best-before. Marking it *Pass* needs the expiry
date. The next box of the same batch starts with the dates already picked.

**Batches & Expiry** (menu: Stock, and Records & Reports for the receiving team) lists every batch:
received, accepted, left in storage and in the production area, used, and
its expiry, with the days left. Batches with stock that have expired or
expire within 30 days are flagged and shown on the home page. Production
dispensing fills in the batch no. and expiry to use first (earliest expiry,
FEFO). When that batch is too small, the rest is filled in from the next one.
A batch that has expired, or with too little left, is refused when a production
batch starts. The batches of an item never show more than its stock.

**Supplies In / Out carries the batch too.** An OUT names the batch it comes
from: the one that expires first is picked, it can't take more than that
batch has left, and an expired batch only goes out as *Damaged / expired*.
A delivery / purchase IN that didn't come through receiving gets a new batch
no. of its own, with an optional expiry date on a calendar. A return goes
back to the batch it came from. Stock from before batch numbers can still go
out with no batch no. What a batch has left counts every Supplies OUT and
finished production batch that named it.

**Delivery documents.** *Delivered by* starts as the supplier's name (from
the PO, or from the supplier picked) and can be changed. The delivery
documents step records three documents, each with its number and its file
(a picture or a PDF): the **delivery receipt (DR)**, the **official receipt
(OR)** and the **acknowledgement receipt (AR)**. All three numbers print on
the receiving report. A missing file or number can be added later on the
delivery's page.

## Module 2: Honey

The steps are: *Log honey containers* (source, weight, number of containers)
→ print a QR label per container → *Check* (moisture % → appearance → PASS
or FAILED, with a suggestion from the 20% moisture guide; the checker
decides).

* **Where it came from:** the harvest place and the tree type can be entered
  when logging, receiving or checking a container. The honey page compares
  passed and failed kilos by place and by tree type.
* **PASS** honey joins sellable honey stock and is used in production
  batches.
* **FAILED** honey is never discarded. It is kept as *Honey for Processing*,
  for the concentrates and infused products, and costs the same per kilo as
  raw honey.
* **Mixing containers:** a batch may combine several containers only when all
  of them passed with the **same moisture reading**. The kilos are reserved
  when the batch starts, taken when it finishes, and freed if it is
  cancelled.
* **Honey used outside a batch** is sent out on its container's page, which
  takes it out of the container and the stock together. Honey that was lost or
  spilled goes out there too, and is listed with the damage.
* **Possible output** is a guide to how many pieces of each size the honey
  can fill. For example, 22 L is 44 x 500 mL, or 22 x 1 L. The person in
  charge decides what to make, and records what was really made.

> `HONEY_PASS_PRODUCTS` and `HONEY_FAIL_PRODUCTS` in `services.py` list the
> products that honey sent out by hand from a container's page may go to.

## Products, recipes and batches

* **Products & Recipes** follows the client's recipe file. A recipe says how
  many pieces one batch makes and how much of each ingredient it takes;
  packaging is per piece. The suggested packaging is a default to confirm,
  and can be changed for each batch.
* A box of lemon or a sack of calamansi is converted with the **latest
  accepted delivery**, which recorded how much was in each. With no delivery
  yet, the amount is asked for when the batch starts.
* **Archived** products are no longer made. They leave the pickers for
  recipes and batches; stock that is left can still be packed or sold, and
  history and reports keep them. Only the admins add, price, archive and
  restore products.
* **A batch may fill several sizes** of one product. At the finish,
  Production records the pieces of each size, what was really used, the
  labor, and any freight or other cost. Far more pieces than planned must be
  confirmed first. An approved batch adds the finished
  goods to stock. Leftover powder can be recorded as a by-product.

## Costing

* **Batch Cost & Income** keeps what each finished batch cost at that day's
  prices (honey, other ingredients, packaging, labor, freight, other) and
  what it could earn. Older batches are estimated at today's prices, and
  marked so. A missing price is named, never counted as free: the profit stays
  blank until it is known, and the first price or cost entered fills it in on
  the batches that miss it. When costs rise,
  the page suggests a price that keeps the margin; it changes only when an
  admin confirms it.
* **Material Prices** records the price of every PO line when its goods pass
  their check, with the line's share of freight, fees, tax and discount.
  Changing a material's **unit asks for its cost again**, because the older
  prices are for the old unit. Kilos can become grams (stock and recipes are
  converted); pieces can become boxes only with no stock and no recipe.
* **Expenses** shows what was spent per week, month or year: issued purchase
  orders, equipment maintenance, and what is typed in (wages, bills,
  deliveries). Payments to suppliers and batch costs are left out, because
  they are the same money again.
* **Costing Settings** (admins only): the weight of a litre of honey (1.4 kg
  by default), the labor rate, and each marketplace's fee, which stays blank
  until it is entered.

## Module 3: Equipment & supplies, every IN and OUT

* **Equipment & Assets** is the client's *Inventory of Assets* (AFP-001 …,
  grouped by category). *Record IN / OUT* covers equipment borrowed, sent for
  repair, lent, disposed, returned, back from repair, or newly purchased.
  Planned work (*Scheduled*) counts as spent once it is started or done; its
  status is changed on the equipment's page. Each piece of equipment has its
  own maintenance log (the *Equipment Maintenance Log* form), and there is a
  printable register.
* **Supplies In / Out** covers raw materials, jars / bottles / packaging,
  production (cleaning) supplies and office supplies. Every IN and OUT records
  who, why and a reference, and moves stock through the ledger.
* **Month-end count** records the physical count per category. **Month-end
  report** prints the client's *Month End Report*: opening, IN, OUT, system
  closing, stock in the system at the count, physical count and variance. Items
  can be counted on different days: a later count adds to the earlier one.

## Module 4: Packing & dispatch

**Teams.** A team packs for one or more platforms, and a platform has one
team. A packer is in one team, and records and helps only there. The packing
head and the Super Admin are not limited to a team.

**Stock.** Finished goods belong to Production. Each team has its own packing
stock:

1. The team sends a *Packing Request*: how many were ordered, how many it
   asks for (with the reason when that differs), and the boxes or tape.
2. Production releases all of it, or part with a remark, or rejects it with a
   reason. What is released moves to the team's packing stock.
3. What is not used is returned to Production on *Packing Stock*. The packing
   head can correct a count, with a reason.

When customers cancel, **the packers correct the number of orders on the
request itself**, with a reason and never below what is already packed.

**Recording.** *Record packing*: platform → main packer and who helped →
products and quantities (plus any damaged while packing) and the packing
materials used → check and save, linked to its packing request. Once a run is
packed, its items are out of the team's packing stock.

Each packed run then goes out in one of two ways:

* **Disbursed:** handed straight to the customer, VIP buyer, walk-in or
  another team (with who received it).
* **Delivered to logistics / courier:** courier, rider, tracking number and
  parcel count.

The *Packing & Dispatch* page totals **packed / disbursed / delivered to the
courier**, per channel, for today, this week, this month or all time. Only
the packing head or the Super Admin can cancel a run: the good pieces go
back, damaged pieces stay written off. The *Packing Monitor* shows ordered,
packed and still to pack, what is overdue, packed per day, and who packed the
most.

**Sales orders.** Confirming an order takes its products out of stock; only
then can it be packed, delivered or returned. It is packed up to what was
ordered, in one run or more. A piece damaged while packing it is replaced
from the team's packing stock. An order that is packed in parts stays open
until the rest is packed, sent and delivered too; when it was packed in more
than one run, the delivery asks which runs it brought. If a delivery fails and
is cancelled, schedule a new one. A return on an open order asks where the
pieces were: with the customer, sent but not arrived, or never sent. A payment
can't be more than what is still owed, and a delivery marked *Delivered* can't
be changed back.

## Module 5: Sales uploads & reports

**Upload sales file:** pick the platform → choose the exported file (Excel
or CSV) → **check the preview**, which shows how many lines are new, how
many were already uploaded, the order date range, and the first lines as
they will be saved → save.

* Built in: **Shopee** (orders export), **TikTok Shop** (settlement order
  details), **Lazada** (orders export) and **Shopify** (orders CSV). Any
  other marketplace is a column mapping, set up under *Uploads → Column
  templates*, not a code change.
* The system recognises a file by its columns and warns if the wrong
  platform was picked.
* **Re-uploading** a newer export of the same orders adds nothing twice and
  **updates** order statuses and amounts that changed. The same product
  listed several times on one order (Lazada does that per piece) is counted
  as often as it is listed.
* The preview says what could not be read: lines without a date, numbers and
  statuses the system doesn't know, and whether 10/04 was read as 4 October
  or 10 April. Lines without a date are counted under *No date*. It also names
  what is left out: total rows, and orders that already count from another
  kind of report (TikTok's settlement and its orders export).
* A Shopify discount code is shared over the lines of its order. A Shopify
  order number with another order date is another order (a second store).
* Orders are grouped as *Completed, In progress, Cancelled, Returned* or
  *Adjustment*. Only the first two count as sales. TikTok tax and fee lines
  are adjustments.
* Listing titles are matched to the catalog by keyword and size (e.g. "Honey
  Lemon Ginger Concentrate 300ml" becomes *Honey Lemon Ginger Concentrate
  300 mL*).

**Sales Reports** has one filter row (date range · daily / weekly / monthly /
yearly · platform) and five tabs:

| Tab | Shows |
|---|---|
| Overview | Net sales, orders, items sold, average order, cancelled/returned, a chart per period by platform, sales by platform, best-selling products |
| By period | The same numbers as a table, one row per day / week / month / year |
| Products | Every product sold, items and net sales, which platforms |
| Orders | Status breakdown, where buyers are, every line (search and filter) |
| Uploads | Every file uploaded; removing an upload removes its sales, except lines another upload has too: those go back to what that upload says |

*Download for Excel* exports the period table as a CSV file.

> **Customer data stays out of git.** Marketplace exports (`sales-platform/`)
> and the sales imported from them (`data/platform_sales.json`,
> `data/platform_imports.json`) contain real buyer names, addresses and phone
> numbers, so `.gitignore` keeps them off GitHub. They live only on the
> computer running the system.

## Supplier Directory and purchasing

**Who does what on a purchase order:** only the **Admin** prepares a PO
(and closes it as delivered or cancels it). The **Super Admin** only gives
the final approval, which issues it; they can open and print POs but have
no Prepare / Cancel / Close buttons, and the server refuses those actions.

**The directory is the client's spreadsheet** ("SUPPLIERS  DIRECTORY
2026.xlsx", 66 suppliers). It was converted once into `seed_suppliers.py`
and the app never reads the .xlsx at start-up. Each supplier has:

* its No. from the sheet, name, address / branch, mobile numbers, contact
  person, items supplied, email and TIN;
* a **supplier type**, the sheet's "Reference" column: Direct Supplier /
  Consolidator, Cooperative, Farmer, Retailer, Reseller, Online shop
  (Shopee) or Other;
* a category (Raw / Production / Packing / Office), which is not in the
  sheet and was chosen from each supplier's items;
* the **catalog items it supplies**: links to the materials list, ticked
  on the supplier's form.

The clean-up applied to the sheet (`supplier_service.clean_sheet`):

* EASYHOME 168's extra item rows are merged into its items.
* "-" is treated as blank.
* Item text typed in the Contact Person column (#15, #16) moves to the
  items.
* Several numbers in one cell are split, and 11-digit mobiles are written
  09xx-xxx-xxxx.

The two *Metro Ace Packaging Corporation* rows are two branches. The same
name is allowed when the address differs, and the address then shows
wherever the supplier is picked.

**Adding suppliers.** Only the Admin adds a supplier, by hand (*New
Records → Add supplier*) or from a newer copy of the spreadsheet (*Supplier
Directory → Import from Excel*: upload → preview → confirm). Either way the
new supplier waits for the Super Admin's approval (see *New records* below).
On import:

* Rows are matched to the directory by name and address, and you can change
  each match.
* A match only fills in fields that are blank in the directory.
* Where the directory and the file disagree, you choose per field; the
  directory's value is kept by default.
* New suppliers are sent to the Super Admin. Once approved they join the
  directory, off the Approved Supplier List unless you ticked that on the
  preview. Their suggested catalog items are linked only if you tick them.
* Importing the same file again changes nothing.

**Purchase request.** The *Preferred supplier* box only takes a supplier
picked from the directory, and only approved suppliers are listed; it can
also be left blank. For an item picked from the materials list, only the
suppliers linked to that item are offered, with its usual supplier filled in
first. For a typed item, or an item no supplier is linked to yet, every
approved supplier is offered and a note says so. The server refuses a typed
name, an unapproved supplier, or a supplier that doesn't supply the picked
item. A line shows the picked supplier's type, contact person and numbers.

**Purchase order.** The supplier list follows the items ticked on the PO:

1. Suppliers that supply all of the ticked items.
2. Suppliers that supply some of them, labelled "supplies 2 of 3 items".
3. Approved suppliers with no catalog items linked.

A supplier that supplies none of the ticked items is left out, and the
server refuses it.

Picking a supplier fills in TIN, address, contact person, contact no. /
email and supplier type:

* Every detail the directory has is **locked** (shown with a lock icon).
  The server takes those details from the directory on save and ignores
  what the browser sent.
* Details the directory has blank stay open to type, and are saved on this
  PO only.
* Someone who may edit suppliers can tick *Also save to the Supplier
  Directory* to fill those blanks in the directory as well.

The PO keeps its own copy of these details, so later edits to the directory
don't change past POs. *Quotation / invoice no.* stays a typed field. Both
it and the supplier type print on the PO.

**Prices and quantities.** Every line needs a unit price, or a tick on *Free of
charge*. Goods ordered by the box and counted by the piece are received by the
piece, and the PO counts them by the box. When a PO is cancelled after part of
it came in, only the rest can be ordered again. A PO for less than the approved
quantity finishes that request line when it is delivered: the rest is not kept open.

**PO totals.** Discount, delivery / freight, optional labor cost and
optional **other / misc. fees** (with what they are for) add up to the grand
total. VAT is either **VAT**, a percentage of the items after the discount,
with the VAT amount worked out as you type, or **NON VAT**. A VAT rate of 0
is recorded as NON VAT, and the printed PO says "NON VAT".

**Supplier payments.** A payment is recorded against one PO, or on account
(not for one PO). Besides the optional proof-of-payment picture, it can
carry **attachments**: the official receipt, invoice, deposit slip, check
copy and the like, as pictures or PDFs, up to 10 per payment, with an
optional note of what they are. More can be attached later from the
payment's page (the paperclip link in the supplier's ledger or on the PO).
Only ledger users (Finance and the admins) can open them.

**Cash & Bank Accounts: only the Super Admin transacts.** Adding, changing,
closing or reopening an account, and recording money in, money out and
transfers between accounts, is the Super Admin's alone (`accounts_transact`).
The Admin and the Finance Admin see the accounts, balances and statements,
and can print them, but the forms are gone and the server refuses those
actions. Supplier payments stay with Finance: a payment recorded on the
Supplier Ledger still names the account it was paid from.

## New records: the Admin adds, the Super Admin approves

Four kinds of record join the system only this way: a **new employee**, a
**supplier**, a **raw material** and a **supply** (packaging, production &
cleaning, or office).

1. The **Admin** opens *New Records* and fills in the form. No other role
   can add these records: the team heads and the catalog page no longer add
   suppliers or materials, and the Super Admin approves rather than adds.
2. What was filled in waits in `creation_requests` and is **not part of the
   system yet**: no list, dropdown or report shows it. The Super Admin is
   notified, and it appears under *Approvals* and on the Employees page for
   new employees.
3. The **Super Admin** opens it and approves it, which creates the record
   after checking it isn't a duplicate. Or they reject it with a reason. The
   Admin is notified either way, and can withdraw a record while it waits.

New materials and supplies start with no stock; stock comes in through
receiving or a count. Editing existing records is unchanged.

## The client's paper forms in the system

| Paper form | Where |
|---|---|
| Raw Materials Receiving and Inspection Report | Receiving Area → Inspection report |
| Batch Manufacturing Record | Production → Batch Records (dispensing & weighing, procedure, yield, QA disposition; an approved batch adds finished goods and uses up the dispensed materials) |
| Daily Production Report | Production → Daily Production Report (IN / OUT / BAL per product, by week or by day) |
| Retention Record | Production → Retention Samples |
| Inventory of Assets | Equipment & Assets → print |
| Equipment Maintenance Log | Equipment & Assets → an equipment item → maintenance log |
| Month End Report (raw, packaging, cleaning, office) | Supplies In / Out → Month-end report |
| General Cleaning & Sanitation Record | Cleaning & Sanitation (pre- and post-production, one area per step) |
| Pest Control Monitoring Record (QMS-PCMR) | Pest Control (monthly; skipped months are flagged) |
| Supplier Directory | Supplier Directory (by Raw / Production / Packing / Office, and by supplier type) |

The demo data comes from these forms: the product list of the Daily
Production Report, the supplies on the month-end reports and the AFP asset
register (`seed_catalog.py`). The Supplier Directory is the client's
spreadsheet (`seed_suppliers.py`), and the demo deliveries and honey come
from its suppliers. No sample purchase request or purchase order is seeded.
Prices, stock levels and reorder levels are demo figures.

---

## QR codes

| Prefix | Points at |
|---|---|
| `RB-<n>` | a receiving box / crate |
| `HC-<n>` | a honey container |
| `PK-<n>` | a packing run |
| `PR-<a>-<b>` | an approved purchase-request item |

*Scan a QR code* takes a handheld scanner, typed input or (in Chrome on
Android) the phone camera. It finds the code anywhere in the scanned text,
shows what it is and where it is, and offers the next action as one
button.

## Notifications

The next team is told when work arrives: deliveries received (production),
inspections done (receiving), honey checked, packing runs sent out (packing
head), packing stock asked for (production) and released or rejected (the
packing team), sales uploaded, sanitation repairs needed and pest activity
(assets head), and low supplies. Admins receive all of them. A notification
links to its page only when you may open it.

---

## Roles

Access is per *module* and is declared once in `security.py`
(`PERMISSIONS`). The same declaration drives both the sidebar and the route
guards.

| Module | Super/Admin | Receiving | Production | Packing head | Packing member | Assets | Finance |
|---|:--:|:--:|:--:|:--:|:--:|:--:|:--:|
| Home, notifications (and the QR scanner, except Finance) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| Stock on hand | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | — |
| Receiving Area | ✅ | ✅ | — | — | — | — | — |
| Raw Material Inspection, Packaging & Supplies Check, Honey Inspection | ✅ | ✅ | ✅ | — | — | — | — |
| Batch records, daily report, retention, recipes | ✅ | — | ✅ | — | — | — | — |
| Packing & Dispatch | Super Admin only | — | — | ✅ | ✅ own team | — | — |
| Packing Requests and Packing Stock | ✅ | — | ✅ releases | ✅ asks | ✅ asks, own team | — | — |
| Packing Teams, Packing Monitor | ✅ | — | — | ✅ | — | — | — |
| Batch Cost & Income, Expenses, Material Prices | ✅ | — | — | — | — | — | ✅ |
| Costing Settings | ✅ | — | — | — | — | — | — |
| Supplier Ledger, Payments Due | ✅ | — | — | — | — | — | ✅ |
| Cash & Bank Accounts | ✅ (only the Super Admin transacts) | — | — | — | — | — | ✅ view |
| Equipment & Assets | ✅ | — | — | — | — | ✅ | — |
| Supplies In / Out | ✅ | ✅ | — | — | — | ✅ | — |
| Cleaning & Sanitation, Pest Control | ✅ | — | ✅ | — | — | ✅ | — |
| Supplier Directory (view, edit) | ✅ | ✅ | ✅ | — | — | ✅ | — |
| New Records: add employee / supplier / material / supply | Admin adds · Super Admin approves | — | — | — | — | — | — |
| Purchase requests | ✅ | ✅ | ✅ | ✅ | — | ✅ | — |
| Purchase orders | ✅ (only the Admin prepares) | — | — | — | — | — | ✅ view |
| Approvals, Reports, Analytics | ✅ | — | — | — | — | — | — |
| Users | ✅ | — | — | — | — | — | — |
| Staff profiles & e-signatures, Employees, MySQL export | Super Admin only | — | — | — | — | — | — |

The Customer Service Admin has sales orders, deliveries and customers. The
Sales Marketing Admin has sales uploads and reports, and asks for stock
release, which an admin approves and Production releases. The admins can open
these too.

---

## Moving to MySQL

`db.SCHEMA` declares every collection as a table, with columns, SQL types,
and primary and foreign keys. Embedded lists (a run's items, a batch
record's dispensing lines, a sanitation record's areas) become child tables.

```bash
python mysql_export.py          # writes export/schema.sql + export/data.sql
mysql -u root -p -e "CREATE DATABASE amamio_ims CHARACTER SET utf8mb4"
mysql -u root -p amamio_ims < export/schema.sql
mysql -u root -p amamio_ims < export/data.sql
```

The Super Admin can also download both files from the **MySQL Export**
screen.

## Upgrading an existing data folder

The first start after an update brings the data folder up to date
(`upgrades.py`), once. Before that it is copied to
`data-backup-before-upgrade-<version>` (with the date and time added when a
copy from another time has that name); if the copy fails, nothing is changed.
That copy can hold buyers' data, so git ignores it.

* Products and recipes follow the client's recipe file. A recipe that someone
  edited is left as it is.
* The recipes now use leftover powders ("Ginger Powder (bulk)", "Turmeric
  Powder (bulk)" and so on). They can't be bought or received, and they
  **start at zero**: put what is already on the shelf in their stock on
  *Materials* (in the menu, or on *Products & Recipes*). After that they grow
  by themselves, when Production records leftover powder on a finished batch.
* Every material's present cost becomes the first line of its price history.
  A material that was never bought can get its cost on *Materials* too.
* One packing team is made per platform. **Each team's packing stock starts
  empty and must be requested from Production** on a packing request before
  the team can pack. Put every packer in a team on *Packing Teams* first.

## Where things live

| Area | Files |
|---|---|
| Home screen | `home.py`, `templates/dashboard.html` |
| Page notes, "What's next" | `page_notes.py`, `next_step.py`, `templates/base.html` |
| Module 1 — receiving, inspection | `receiving.py`, `templates/receiving/` |
| Module 2 — honey | `honey.py`, `templates/honey/` |
| Module 3 — equipment, supplies | `assets.py`, `supplies.py`, `assets_service.py`, `templates/assets/`, `templates/supplies/` |
| Module 4 — packing & dispatch | `packing.py`, `packing_service.py`, `templates/packing/` |
| Packing requests and stock, teams, monitor | `packing_requests.py`, `packing_teams.py`, `packing_monitor.py`, `templates/packing_requests/`, `templates/packing_teams/`, `templates/packing_monitor/` |
| Module 5 — sales uploads & reports | `platforms.py`, `platform_service.py`, `charts.py`, `xlsx.py` |
| Production records | `production.py`, `production_service.py`, `templates/production/` |
| Products & recipes | `catalog.py`, `templates/catalog/` |
| Batch cost and income, costing settings | `costing.py`, `costing_service.py`, `settings_service.py`, `templates/costing/` |
| Material prices | `material_prices.py`, `prices_service.py`, `templates/material_prices/` |
| Expenses | `expenses.py`, `expenses_service.py`, `templates/expenses/` |
| Sanitation, pest control | `facility.py`, `facility_service.py`, `templates/facility/` |
| New records (Admin adds, Super Admin approves) | `additions.py`, `additions_service.py`, `templates/additions/` |
| Supplier directory, import, item links | `suppliers.py`, `supplier_service.py`, `seed_suppliers.py`, `templates/suppliers/` |
| Purchase requests and orders | `requests_bp.py`, `purchasing.py`, `purchasing_service.py`, `templates/requests/`, `templates/purchasing/` |
| Business rules (stock, receiving, honey, packing) | `services.py`: all stock changes go through `adjust_stock` |
| Step-by-step flows, shared UI | `static/js/app.js` (wizard, tooltips), `static/css/flow.css` |
| Printable paper forms | `templates/_paper.html` |
| Users & access | `auth.py`, `security.py` |
| Storage & migration | `db.py`, `mysql_export.py`, `upgrades.py` |
| Demo data | `seed.py`, `seed_catalog.py`, `seed_suppliers.py` |

`xlsx.py` reads `.xlsx` and `.csv` with the standard library only, so
importing marketplace exports and the supplier spreadsheet needs no pandas
or openpyxl.

## Testing

```bash
python smoke_test.py
```

The smoke test runs against a throwaway folder and never touches `data/`.
It covers:

* every login and the role guards;
* receiving → inspection with usable / can't use / damaged, Hold and its
  decision, and QR label contents;
* honey PASS/FAILED routing, mixing containers and allocation by kg;
* batches of several sizes, their cost and possible income, material prices
  and expenses;
* packing teams, requests, release and stock; packing → disbursed or handed
  to the courier;
* what each page says is next, for every status, and that its link opens;
* sales upload, preview and re-upload, the Shopee per-line amount, TikTok
  adjustments, a Shopify CSV, and the CSV export;
* approvals and QR receive, orders and payment;
* two people pressing the same button at once, accounts and sessions, a data
  file that can't be read, and a first start that was cut off;
* the MySQL export, and the upgrade of an older data folder.
