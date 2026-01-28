import discord
from discord import app_commands
from discord.ext import commands
import os
import sqlite3
from datetime import datetime
from dotenv import load_dotenv
from typing import List, Optional, Tuple

load_dotenv()


def _parse_channel_id(raw: Optional[str]) -> Optional[int]:
    if not raw:
        return None
    raw = raw.strip()
    return int(raw) if raw.isdigit() else None


HR_STAFF_CHANNEL_ID = _parse_channel_id(os.getenv("HR_STAFF_CHANNEL_ID"))
HR_STAFF_USER_ID = _parse_channel_id(os.getenv("HR_STAFF_USER_ID"))
DB_PATH = os.getenv("HR_DB_PATH", "social_credit.db")


def _init_hr_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS hr_report_counts (
                offending_user_id INTEGER PRIMARY KEY,
                report_count INTEGER DEFAULT 0,
                last_reported TIMESTAMP
            )"""
        )
        conn.commit()


def _increment_report_count(offending_user_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """INSERT INTO hr_report_counts (offending_user_id, report_count, last_reported)
               VALUES (?, 1, ?)
               ON CONFLICT(offending_user_id)
               DO UPDATE SET report_count = report_count + 1, last_reported = excluded.last_reported
            """,
            (offending_user_id, datetime.utcnow()),
        )
        conn.commit()


class RatingSelect(discord.ui.Select):
    def __init__(self, placeholder: str, attr_name: str):
        options = [discord.SelectOption(label=str(i), value=str(i)) for i in range(1, 6)]
        super().__init__(
            placeholder=placeholder,
            min_values=1,
            max_values=1,
            options=options
        )
        self.attr_name = attr_name

    async def callback(self, interaction: discord.Interaction):
        setattr(self.view, self.attr_name, self.values[0])
        await interaction.response.defer()


class ChoiceSelect(discord.ui.Select):
    def __init__(self, placeholder: str, attr_name: str, options: List[discord.SelectOption]):
        super().__init__(
            placeholder=placeholder,
            min_values=1,
            max_values=1,
            options=options
        )
        self.attr_name = attr_name

    async def callback(self, interaction: discord.Interaction):
        setattr(self.view, self.attr_name, self.values[0])
        await interaction.response.defer()


class SubmitHRButton(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Submit HR Report", style=discord.ButtonStyle.success)

    async def callback(self, interaction: discord.Interaction):
        view = self.view
        if not isinstance(view, HRReportView):
            await interaction.response.send_message("Something went wrong.", ephemeral=True)
            return
        if not view.is_complete():
            await interaction.response.send_message(
                "Please select all dropdowns before submitting.",
                ephemeral=True
            )
            return
        await view.submit(interaction)


class HRReportView(discord.ui.View):
    def __init__(
        self,
        requester_id: int,
        report_data: dict,
        offending_member: discord.Member,
        timeout: int = 600,
    ):
        super().__init__(timeout=timeout)
        self.requester_id = requester_id
        self.report_data = report_data
        self.offending_member: Optional[discord.Member] = offending_member
        self.useful_rating: Optional[str] = None
        self.recommend_rating: Optional[str] = None
        self.continue_using: Optional[str] = None
        self.message: Optional[discord.InteractionMessage] = None

        self.add_item(RatingSelect("Have you found this form useful? (1-5)", "useful_rating"))
        self.add_item(RatingSelect("How likely are you to recommend HR? (1-5)", "recommend_rating"))
        self.add_item(
            ChoiceSelect(
                "Will you continue using HR?",
                "continue_using",
                options=[
                    discord.SelectOption(label="Yes", value="Yes"),
                    discord.SelectOption(label="No", value="No"),
                    discord.SelectOption(label="Maybe", value="Maybe"),
                ]
            )
        )
        self.add_item(SubmitHRButton())

    def disable_all_items(self):
        for item in self.children:
            item.disabled = True

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message(
                "Only the original reporter can use these controls.",
                ephemeral=True
            )
            return False
        return True

    async def on_timeout(self):
        self.disable_all_items()
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    def is_complete(self) -> bool:
        return all([self.useful_rating, self.recommend_rating, self.continue_using])

    def _normalized_field(self, value: Optional[str]) -> str:
        if value is None:
            return "Not provided"
        cleaned = value.strip()
        return cleaned if cleaned else "Not provided"

    def build_embed(self, interaction: discord.Interaction) -> discord.Embed:
        report = self.report_data
        embed = discord.Embed(
            title="HR Report",
            color=discord.Color.orange(),
            timestamp=discord.utils.utcnow()
        )
        embed.add_field(
            name="Reporting User",
            value=f"{interaction.user.mention} (ID: {interaction.user.id})",
            inline=False
        )
        guild_name = interaction.guild.name if interaction.guild else "Unknown"
        guild_id = interaction.guild.id if interaction.guild else "Unknown"
        embed.add_field(name="Guild", value=f"{guild_name} (ID: {guild_id})", inline=False)
        embed.add_field(
            name="Offending User",
            value=(
                f"{self.offending_member.mention} (ID: {self.offending_member.id})"
                if self.offending_member else "Not selected"
            ),
            inline=False
        )
        embed.add_field(
            name="Describe the Offense",
            value=self._normalized_field(report.get("offense_description")),
            inline=False
        )
        embed.add_field(
            name="Recommended Remediation",
            value=self._normalized_field(report.get("recommended_action")),
            inline=False
        )
        embed.add_field(
            name="HR Improvement Suggestions",
            value=self._normalized_field(report.get("suggestions")),
            inline=False
        )
        embed.add_field(name="Form Useful (1-5)", value=str(self.useful_rating), inline=True)
        embed.add_field(name="Recommend HR (1-5)", value=str(self.recommend_rating), inline=True)
        embed.add_field(name="Continue Using HR", value=str(self.continue_using), inline=True)
        embed.add_field(
            name="Submitted At (UTC)",
            value=discord.utils.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC"),
            inline=False
        )
        return embed

    async def _resolve_staff_target(
        self, interaction: discord.Interaction
    ) -> Tuple[Optional[discord.abc.Messageable], Optional[str]]:
        if not HR_STAFF_CHANNEL_ID and not HR_STAFF_USER_ID:
            return None, "HR_STAFF_CHANNEL_ID or HR_STAFF_USER_ID must be configured."
        if not interaction.guild:
            return None, "This command can only be used in a server."

        if HR_STAFF_USER_ID:
            try:
                user = interaction.client.get_user(HR_STAFF_USER_ID)
                if user is None:
                    user = await interaction.client.fetch_user(HR_STAFF_USER_ID)
                dm_channel = await user.create_dm()
                return dm_channel, None
            except discord.NotFound:
                return None, "HR staff user was not found."
            except discord.Forbidden:
                return None, "I don't have permission to DM the HR staff user."
            except discord.HTTPException:
                return None, "Failed to DM the HR staff user."

        channel = interaction.guild.get_channel(HR_STAFF_CHANNEL_ID)
        if channel is None:
            try:
                channel = await interaction.client.fetch_channel(HR_STAFF_CHANNEL_ID)
            except discord.NotFound:
                return None, "HR staff channel was not found."
            except discord.Forbidden:
                return None, "I don't have permission to access the HR staff channel."
            except discord.HTTPException:
                return None, "Failed to reach the HR staff channel."

        if isinstance(channel, discord.abc.GuildChannel) and channel.guild.id != interaction.guild.id:
            return None, "HR staff channel must be in this server."
        if not hasattr(channel, "send"):
            return None, "HR staff channel is not messageable."
        return channel, None

    async def submit(self, interaction: discord.Interaction):
        self.disable_all_items()
        await interaction.response.edit_message(view=self)

        channel, error = await self._resolve_staff_target(interaction)
        if error:
            await interaction.followup.send(error, ephemeral=True)
            return

        embed = self.build_embed(interaction)
        try:
            await channel.send(embed=embed)
        except discord.Forbidden:
            await interaction.followup.send(
                "I don't have permission to send messages to the HR staff target.",
                ephemeral=True
            )
            return
        except discord.HTTPException:
            await interaction.followup.send(
                "Failed to send the HR report to the staff target.",
                ephemeral=True
            )
            return

        if self.offending_member:
            _increment_report_count(self.offending_member.id)

        await interaction.followup.send("HR report submitted successfully.", ephemeral=True)


class HRReportModal(discord.ui.Modal):
    def __init__(self, offending_member: discord.Member):
        super().__init__(title="HR Report")
        self.offending_member = offending_member
        self.offense_description = discord.ui.TextInput(
            label="Describe the offense",
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=1000
        )
        self.recommended_action = discord.ui.TextInput(
            label="What action do you recommend for remediation?",
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=1000
        )
        self.suggestions = discord.ui.TextInput(
            label="Any suggestions to help make HR better?",
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=1000
        )
        self.add_item(self.offense_description)
        self.add_item(self.recommended_action)
        self.add_item(self.suggestions)

    async def on_submit(self, interaction: discord.Interaction):
        report_data = {
            "offense_description": self.offense_description.value,
            "recommended_action": self.recommended_action.value,
            "suggestions": self.suggestions.value,
        }
        view = HRReportView(
            requester_id=interaction.user.id,
            report_data=report_data,
            offending_member=self.offending_member,
        )
        await interaction.response.send_message(
            "Please complete the ratings below and submit your report.",
            ephemeral=True,
            view=view
        )
        try:
            view.message = await interaction.original_response()
        except discord.HTTPException:
            pass


class HRReportCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        _init_hr_db()

    @app_commands.command(name="hr", description="Submit a private HR report.")
    @app_commands.describe(offending_user="Member to report")
    @app_commands.guild_only()
    async def hr(self, interaction: discord.Interaction, offending_user: discord.Member):
        await interaction.response.send_modal(HRReportModal(offending_user))


async def setup(bot: commands.Bot):
    await bot.add_cog(HRReportCog(bot))
