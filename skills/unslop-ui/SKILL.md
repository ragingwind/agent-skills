---
name: unslop-ui
description: >-
  Use when building, editing, or reviewing frontend UI (pages, components,
  forms, tables, modals, empty states, skeletons, and UI copy) to cut visual
  clutter, extra text, and noisy interface patterns.
---

# Unslop UI

Apply these 40 rules and the additional rules when building, editing, or reviewing UI.

## 1. No colored left borders

- Do not use colored left borders for emphasis.

Before: Each row in an order list has a different colored left border.
After: No left borders. Each light gray row shows only the product name, customer name, amount, and time.

## 2. Delete extra text

- Delete any text the user does not need to complete the task. Avoid over-explaining with sublabels.
- Give each HTML input a single label. Add a sublabel only to show an error.
- Put helpful but secondary notes in a tooltip.
- State each fact only once per page.

Before: An export screen has descriptions under the title, every field, and the button ("Select the account to export", "Click this button to start the export").
After: Only the title, account, date range, format, and export button remain.

## 3. Never nest modals

- Do not open a modal on top of another modal. Find or suggest another pattern.

Before: Modals for new event, add attendee, create group, and confirm group deletion stack on top of one another.
After: Only the new event modal opens. Typing a name in the attendee field shows a suggestion list, and selected people appear as chips inside the field.

## 4. Write plain copy

- State facts directly. Avoid slogans, clever headings, and "X, not Y" phrasing.
- Use the same term for a concept across every screen.

Before: "Your files, finally free" / After: "Files"
Before: "Let's go!" / After: "Upload files"
Before: "Room to breathe" / After: "Storage"
Before: "Sleep well tonight" / After: "Backups"
Before: "Better together, not apart" / After: "Shared folders"
Before: "Goodbye, clutter!" / After: "Deleted files"

## 5. Critique it, then delete more

- Critique the screen yourself and delete more before showing the result.
- Include as little as possible. Keep the page free of extra text or UI clutter.
- Delete low-value data such as unnecessary counts, timestamps, KPI tiles, and ratio bars. Keep data the user can act on.
- Hide sections that do not apply.
- When you remove UI, clean up unused connecting code and dead code as well.

Before: A bookings screen has a welcome banner, stat cards, filters, and booking channels.
After: Only the title, add booking button, guest name, property, and dates remain.

## 6. Badges are for exceptions

- Use badges only for exceptions the user needs to notice.
- Do not use badges for default states or plain metadata.

Before: Every row in a shipment list has a badge ("Delivered", "On time", "Delayed").
After: Only delayed rows have a "Delayed" badge. Other rows use secondary text such as "Arrives Dec 23".

## 7. No layout shift

- Reserve space ahead of time for loading, hover, and selected states.
- Do not change font weight on selection.

Before: A photo loads late and pushes the booking button down.
After: A placeholder of the same size holds the photo's spot so the button stays in place.

## 8. Make the full row clickable

- Make the entire row the click target.
- Show that the row is clickable before hover.

Before: Only the "View" link at the end of the row is clickable.
After: The entire row is clickable. A chevron sits at the end of the row, and hovering changes the background color of the whole row.

## 9. Study real apps

- When accessible, check Mobbin or similar references for the same kind of screen and best practices.
- Follow the layout common across real apps.

Before: On a checkout screen, the order total sits under the title, far from the order button.
After: Matching common checkout layouts, the total sits right above the order button.

## 10. Use one skeleton

- Show a single skeleton that matches the final layout. Do not chain multiple skeletons in sequence.
- Do not show an empty state while loading.
- Show an empty state with a CTA only when the user can add the missing data.

Before: A card-grid skeleton, "No messages yet", a horizontal bar skeleton, and the real list appear one after another.
After: A single skeleton shaped like the real list appears and transitions directly into the real list.

## 11. No glows or gradients

- Do not use glows or gradients on text, cards, or buttons. Use solid colors.

Before: The pricing screen's heading, pricing cards, and buttons have purple gradients and glows.
After: The heading is black, the pricing cards are light gray, and the buttons are solid black.

## 12. Emoji are not icons

- Use a consistent icon set instead of emoji.
- Pick an icon that matches the item's meaning. Do not use decorative icons.

Before: The menu uses money bag, rocket, fire, and party popper emoji.
After: Budget uses a wallet icon, savings goals use a flag, bills use a receipt, and sharing uses a people icon. All use the same line style.

## 13. No fake live dots

- Use a pulsing dot only for items that are actually active right now. Do not use it as decoration.

Before: The call list has a "Live" badge next to the heading, and every row, including scheduled calls, has a pulsing green dot.
After: There is no "Live" badge. Only the single call currently in progress has a green dot.

## 14. No eyebrow labels

- Do not place a small label above a heading.
- Do not use all-caps text or zero-padded numbers ("01", "02").

Before: A "POTTERY, REIMAGINED" label sits above the heading.
After: It starts directly with the heading "Learn to throw a pot in six weeks".

## 15. Fix your scrollbar

- Do not leave wide default scrollbars on scrollable areas. Use a thin scrollbar.
- Prevent the content width from shifting when a scrollbar appears.

Before: Expanding a list shows a wide scrollbar with arrows and pushes the content to the left.
After: A thin scrollbar appears in the margin beside the content, and the content stays in place.

## 16. Buttons name the action

- Name the exact action the button performs. Do not use generic labels like "Submit", "OK", or "Confirm".

Before: "Submit" / After: "Send invite"
Before: "OK" / After: "Create term"
Before: "Confirm" / After: "Archive class"

## 17. Use fewer font sizes

- Limit a screen to around 3 font sizes. Use the same size for text with the same role.
- Show differences in importance with font weight and color.

Before: Seven lines of text in a booking card all use different font sizes.
After: Only 3 sizes are used: heading, primary details (date, location, price), and secondary details (time, address, notes).

## 18. Avoid unusual characters

- Do not use symbols like `¶` or `§` for decoration or numbering.
- Do not join clauses with em dashes or ellipses. Use commas or conjunctions.
- Do not wrap UI names in quotation marks in UI copy.
- Do not join words with separator characters (`word · word`, `a | b`). Use a layout that fits the content.

Before: "¶ Returns" / After: "Returns"
Before: "§ 1 How to send it back" / After: "How to send it back"
Before: "On your card in 3 days — often sooner" / After: "On your card in 3 days, often sooner"
Before: "Write to us… we'll reply today" / After: "Write to us, and we'll reply today"
Before: `Click "Save" to continue` / After: `Click Save to continue`

## 19. Don't invent numbers

- Do not write unverified customer counts, uptime claims, or speed multipliers.
- Show what the product actually does instead of made-up numbers.

Before: A product intro shows "10,000+ Happy customers", "99.9% Uptime", and "10x Faster".
After: It shows the product's actual inventory list: "Oat milk, 6 left", "Rye bread, 2 left", "Eggs, Order today".

## 20. Reuse components

- Use an existing component before building a new one.
- Use the same control for the same kind of choice.
- Apply changes consistently across sibling pages in scope, and flag inconsistencies on out-of-scope sibling pages.

Before: Notification settings use a toggle, checkbox, dropdown, and segmented control across different rows for turning options on and off.
After: Every row uses the same toggle.

## 21. Don't draw your photos

- Do not replace needed photos with gradients or illustrations drawn from shapes.
- Use real photos that show the actual item.

Before: Listing thumbnails use nearly identical sun-and-hill illustrations with only the colors changed.
After: Real photos show an apartment living room, a forest cabin, and a lakeside house.

## 22. Never use the sparkles icon

- Do not add a sparkles icon (such as `IconSparkles`) to mark AI features.
- Show only the action name on AI action buttons.

Before: The "Summarize", "Improve", and "Shorten" buttons on a mail screen all have sparkles icons.
After: Only "Summarize", "Improve", and "Shorten" appear, with no icons.

## 23. Write dates and numbers one way

- Use a single date format consistently.
- Use a consistent currency symbol position, thousands separator, and number of decimal places for amounts.

Before: Dates mix "Jan 4, 2027", "01/05/27", "2027-01-06", "7th of January", and "Friday".
After: "Jan 4, 2027", "Jan 5, 2027", "Jan 6, 2027", "Jan 7, 2027", "Jan 8, 2027"

Before: Amounts mix "$1,250.00", "980 USD", "$1.4k", "2310$", and "$ 615".
After: "$1,250.00", "$980.00", "$1,400.00", "$2,310.00", "$615.00"

## 24. Use color only for meaning

- Do not use color just to decorate or differentiate items.
- Use color only for states the user needs to notice.

Before: Every row in a plant list uses a different color for its icon, location, and watering date, and the add button is purple.
After: Only "Water today" on rows needing water today is red. Everything else is black and gray.

## 25. Highlight rows on hover

- Change the background color of the entire row when hovering over a clickable row.

Before: Moving the cursor over a row in a bookings list causes no visual change.
After: The entire hovered row changes to a light gray background.

## 26. One primary button

- Style only the single most important action on a view as a filled primary button.
- Style remaining buttons as light-background secondary buttons.

Before: "Edit", "Download", "Duplicate", and "Send invoice" on an invoice screen are all solid black buttons.
After: Only "Send invoice" is black and wider. The other three are light gray.

## 27. Delete AI words

- Delete words like "seamlessly", "effortless", "unlock", "supercharge", "elevate", "game-changing", and "cutting-edge".
- Keep only the feature name and plain facts that remain.

Before: "Seamlessly plan the week" / After: "Plan the week"
Before: "Unlock effortless shift swaps" / After: "Shift swaps"
Before: "Staff trade shifts in a game-changing way" / After: "Staff trade shifts"
Before: "Supercharge your time off" / After: "Time off"
Before: "Approve requests seamlessly from your phone" / After: "Approve requests from your phone"
Before: "Elevate your payroll" / After: "Payroll"
Before: "Export hours with cutting-edge precision" / After: "Export hours"

## 28. Use fewer borders

- Never put a border inside another border.
- Separate groups with headings and spacing.

Before: An account screen puts borders around the outer container, groups, rows, and values, stacking four layers deep.
After: No borders. "Plan" and "Last bill" groups are separated by headings and spacing.

## 29. Keep every page the same width

- Use the project's shared page container to keep content across every page at the same width and starting position.
- Keep content from shifting horizontally when switching tabs.

Before: The "Overview", "Cards", and "Settings" tabs each have different content widths.
After: All three tabs share the same content width and horizontal alignment.

## 30. Align everything exactly

- Align the left edges of headings, labels, input fields, and buttons on the same line.
- Keep input fields and side-by-side controls the same width and height.

Before: On an add-customer form, the heading, inputs, and button sit at slightly different left offsets, and inputs have different widths and heights.
After: Every element's left edge lines up, and all input fields share the same dimensions.

## 31. Make it feel like one app

- Keep title position and size, row spacing, and button position, size, and corner radius consistent across screens.
- Keep time format, capitalization, and button naming style consistent across every screen.

Before: The "Classes", "Bookings", and "My Profile" screens differ in title alignment and size as well as button shape and placement. Times mix "18:00" and "6:00 PM", and buttons read "Book Class", "Add booking", and "Edit".
After: All three screens share the same title, row, and button positions and sizes. All times use the "6:00 PM" format. Titles are "Classes", "Bookings", and "Profile", and buttons are "Book class", "Add booking", and "Edit profile".

## 32. No toast for the obvious

- Do not show a success toast for an action whose result is immediately visible on screen.

Before: Every time a settings toggle is switched on, a "Success! Setting updated successfully." toast appears, stacks up, and covers other settings.
After: Only the toggle state changes, with no toast.

## 33. Say what went wrong

- State the cause and how to fix it in error messages. Do not write only "Something went wrong".
- Highlight the item with the problem.
- Name the button after the action that resolves the issue.

Before: "Oops! Something went wrong. Please try again later." with a "Try again" button.
After: "Your card expired in November. Pay with another card." The expired card's border and expiration date are red, and the button reads "Change card".

## 34. Line up your numbers

- Right-align numbers stacked vertically.
- Use tabular numerals so every digit has the same width.
- Use the same number of decimal places.

Before: Invoice amounts are left-aligned with varying digit widths, so decimal points and place values do not line up.
After: Amounts are right-aligned with equal-width digits, so decimal points and place values align vertically across every row, including the total.

## 35. No arrows on buttons

- Do not add decorative arrows after button labels.
- Make items that open an external site into links with an external link icon instead of buttons.
- Keep chevrons on rows that navigate to a detail screen.

Before: Buttons read "Book now →", "Get a quote →", and "Visit our shop →".
After: "Book now" and "Get a quote" are buttons without arrows. "Visit our shop" is an underlined link with an external link icon.

## 36. Use words customers know

- Use words customers use instead of internal terms, codebase internals, device code names, or technical jargon.
- Write states in terms the customer can understand and act on.

Before: "Unit-01" / After: "Living room vacuum"
Before: "Umbilical cable: DISCONNECTED" / After: "Charger: Unplugged"
Before: "Internal battery: 04:58" / After: "Battery: 5 minutes left"
Before: "A.T. Field: DETECTED" / After: "Blocked by: A chair"
Before: "Initiate retrieval" / After: "Send home"

## 37. No grid backgrounds

- Do not put decorative grid lines on screen backgrounds.

Before: Faint grid lines sit behind the heading and buttons on an intro screen.
After: The background is solid white.

## 38. Stop fading everything in

- Do not fade content in as the user scrolls.
- Content at the scrolled position should be visible immediately.

Before: Scrolling down shows blank space first while showtimes and prices slowly fade in.
After: Showtimes and prices are visible right away while scrolling.

## 39. Number only real steps

- Add numbers only to steps performed in order.
- Do not number unordered lists of features or benefits.

Before: The benefits list "Careful packing", "Free storage", and "Weekend moves" has "01", "02", and "03".
After: The benefits list has no numbers. Only the actual sequence ("Pick a date", "Pack your boxes", "We carry them") is numbered 1, 2, 3.

## 40. Match nested corners

- Match an inner element's border radius to the outer element's radius and padding: set the inner radius to the outer radius minus the gap between them.
- Use the same radius for elements inside the same container.

Before: Inside a rounded card, the photo and "Ask a question" button have sharp corners, while the "Book cabin" button is overly round.
After: The photo and both buttons share the same radius, following the curve of the card's corners.

## Additional rules

### Layout

- Place related items close together and leave larger gaps between groups.
- Place controls next to what they change.
- Make primary content visible without scrolling on a 14-inch laptop. Check narrow widths as well.
- Give each view one primary focal element. Keep pages simple without making them bland.
- Use available width before wrapping or truncating. Do not add separate max-width limits to text.

### Visuals

- Show logos instead of text for brands, dependencies, and integrations when available.
- Use monospace only for code, commands, IDs, or where the existing design system explicitly styles buttons or badges in monospace. Use the body font for dropdown and menu options.
- Draw charts with straight lines and square marks. Always show standalone points.

### Behavior

- Show a summary first. Show part of a long list and add "Show more".
- Store tab and filter state in the URL so it persists across sharing and reloads.

### Workflow

- For major redesigns, present around 3 structurally different options first using a design tool (Paper, Figma, Subframe) or wireframes and mockups. Do not write production code until the user chooses a direction.
