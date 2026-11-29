import flet as ft

from database import load_payments_summary, load_state_abbreviations


async def main(page: ft.Page):
    counter = ft.Text("0", size=50, data=0)

    def increment_click(e: ft.Event[ft.FloatingActionButton]):
        counter.data += 1
        counter.value = str(counter.data)

    payments = ft.Text("loading payment data…", size=14, italic=True)

    async def refresh_payments(_e) -> None:
        abbr = None if state_filter.value in (None, "", "all") else state_filter.value
        payments.value = "loading payment data…"
        page.update()
        payments.value = await load_payments_summary(abbr)
        page.update()

    state_filter = ft.Dropdown(
        key="state_filter",
        label="State filter",
        width=220,
        value="all",
        options=[ft.DropdownOption(key="all", text="All states")],
        on_select=refresh_payments,
    )

    page.floating_action_button = ft.FloatingActionButton(
        icon=ft.Icons.ADD, key="increment", on_click=increment_click
    )
    page.add(
        ft.SafeArea(
            expand=True,
            content=ft.Container(
                content=ft.Column(
                    [
                        counter,
                        state_filter,
                        payments,
                    ],
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    spacing=24,
                ),
                alignment=ft.Alignment.CENTER,
            ),
        )
    )
    state_filter.options.extend(
        ft.DropdownOption(key=abbr, text=abbr)
        for abbr in await load_state_abbreviations()
    )
    payments.value = await load_payments_summary(state_filter.value or None)
    page.update()


if __name__ == "__main__":
    ft.run(main)
