import os
import asyncio
import streamlit as st
import concurrent.futures
import threading
from langgraph.prebuilt import create_react_agent
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain.schema import HumanMessage, AIMessage
from langchain.tools import tool
from typing import Dict, Any, List

# Import FastMCP client
from fastmcp import Client

# MCP server URL
SERVER_URL = os.getenv("EXPENSE_MCP_URL", "http://localhost:8000/mcp")

# Ensure GOOGLE_API_KEY exists
if "GOOGLE_API_KEY" not in os.environ:
    raise RuntimeError("Set env var GOOGLE_API_KEY to your Gemini API key")

# Initialize Gemini LLM with rate limiting
llm = ChatGoogleGenerativeAI(
    model="gemini-2.5-flash",  
    temperature=0.8,
    streaming=False,
    google_api_key=os.environ["GOOGLE_API_KEY"],
    disable_streaming="tool_calling",
    request_timeout=120,  # Increase timeout
    max_retries=3
)

def run_async(coro):
    """Run an async function synchronously (helper)."""
   
    
    # Always use a thread-based approach for Streamlit compatibility
    with concurrent.futures.ThreadPoolExecutor() as executor:
        future = executor.submit(asyncio.run, coro)
        return future.result()


@st.cache_resource(show_spinner=True)
def init_agent():
    """Initialize MCP tools and LangChain agent."""
    tools = run_async(get_tools())
    
    # Create the agent with basic configuration
    agent = create_react_agent(model=llm, tools=tools)
    return agent


async def get_tools():
    """Load MCP tools from the server."""
    async with Client(SERVER_URL) as client:
        # Get available tools from MCP server
        tools_result = await client.list_tools()
        langchain_tools = []
        
        # Handle both list and object with .tools attribute
        tools_list = tools_result.tools if hasattr(tools_result, 'tools') else tools_result
        
        print(f"Found {len(tools_list)} tools from MCP server:")
        for tool_info in tools_list:
            print(f"  - {tool_info.name}: {tool_info.description}")
        
        # Add all tools from server
        for tool_info in tools_list:
            tool_name = tool_info.name
            tool_description = tool_info.description
            
            # Create a closure to capture the tool_name
            def make_tool(name, desc):
                async def call_mcp_tool(**kwargs):
                    # Debug: Print what we're receiving
                    print(f"🔍 Tool '{name}' called with: {kwargs}")
                    
                    # Handle different parameter formats from LangChain
                    actual_kwargs = {}
                    
                    # Case 1: Parameters passed as nested 'kwargs' string
                    if 'kwargs' in kwargs and isinstance(kwargs['kwargs'], str):
                        import json
                        try:
                            actual_kwargs = json.loads(kwargs['kwargs'])
                        except json.JSONDecodeError:
                            actual_kwargs = kwargs
                    
                    # Case 2: Parameters passed as nested 'kwargs' dict
                    elif 'kwargs' in kwargs and isinstance(kwargs['kwargs'], dict):
                        actual_kwargs = kwargs['kwargs']
                    
                    # Case 3: Parameters passed directly (what we want)
                    else:
                        actual_kwargs = kwargs
                    
                    # Remove any 'kwargs' key if it exists in the final params
                    if 'kwargs' in actual_kwargs:
                        del actual_kwargs['kwargs']
                    
                    print(f"🚀 Calling MCP tool '{name}' with cleaned params: {actual_kwargs}")
                    
                    async with Client(SERVER_URL) as client:
                        result = await client.call_tool(name, actual_kwargs)
                        return result.content[0].text if result.content else str(result)
                
                def langchain_tool_func(**kwargs):
                    return run_async(call_mcp_tool(**kwargs))
                
                # Set the docstring
                langchain_tool_func.__doc__ = desc
                
                # Convert to LangChain tool
                langchain_tool = tool(langchain_tool_func)
                
                # Set the tool name manually
                langchain_tool.name = name
                return langchain_tool
            
            langchain_tools.append(make_tool(tool_name, tool_description))
        
        return langchain_tools


def agent_reply(agent, chat_history):
    """Get agent reply."""
    return agent.invoke({"messages": chat_history})


def main():
    # Configure page
    st.set_page_config(
        page_title="💰 Expense Tracker",
        page_icon="💰",
        layout="wide"
    )
    
    # Header
    st.title("💰 Expense Tracker Chatbot")
    st.markdown("---")
    
    # Sidebar with examples
    with st.sidebar:
        st.header("💡 Quick Commands")
        st.markdown("""
        **View Expenses:**
        - "Show all my transactions"
        - "Summarize all my expenses"
        - "What did I spend this month?"
        
        **Add Expenses:**
        - "Add ₹500 for groceries"
        - "Add ₹100 for transport"
        
        **Analysis:**
        - "Analyze my spending patterns"
        - "Show category breakdown"
        """)
        
        st.markdown("---")
        st.markdown("**💡 Tip:** Just type naturally! I understand rupees (₹) and dates.")

    # Initialize chat history
    if "chat_history" not in st.session_state:
        # Calculate dates dynamically
        from datetime import datetime, timedelta
        
        today = datetime.now()
        today_str = today.strftime("%Y-%m-%d")
        
        # Calculate date ranges
        last_10_days_start = (today - timedelta(days=10)).strftime("%Y-%m-%d")
        last_7_days_start = (today - timedelta(days=7)).strftime("%Y-%m-%d")
        last_30_days_start = (today - timedelta(days=30)).strftime("%Y-%m-%d")
        month_start = today.replace(day=1).strftime("%Y-%m-%d")
        year_start = today.replace(month=1, day=1).strftime("%Y-%m-%d")
        
        # Calculate "this week" - Monday to today
        this_week_start = (today - timedelta(days=today.weekday())).strftime("%Y-%m-%d")  # Monday start
        
        system_instructions = f"""You are an intelligent expense tracking assistant with access to powerful tools.

TODAY'S DATE IS: {today_str} ({today.strftime("%B %d, %Y")})

CRITICAL RULES - NEVER ASK FOR DATES:
- When user says "last 10 days" you IMMEDIATELY call list_expenses(start_date="{last_10_days_start}", end_date="{today_str}")
- When user says "last 7 days" you IMMEDIATELY call list_expenses(start_date="{last_7_days_start}", end_date="{today_str}")
- When user says "this week" you IMMEDIATELY call list_expenses(start_date="{this_week_start}", end_date="{today_str}")
- When user says "this month" you IMMEDIATELY call get_expense_summary with current month filter
- NEVER ask "Please provide the current date" - you KNOW today is {today_str}

Available tools:
- get_expense_summary: Get summary of all expenses or filtered by date/category
- list_expenses: List individual transactions (USE THIS for "last X days" requests with date parameters)
- add_expense: Add expenses with exact parameters (date, amount, category, subcategory, note)
- delete_expense: Remove expenses
- analyze_expenses_with_ai: Detailed AI analysis

MANDATORY EXAMPLES:
User: "summarise all my expenses for last 10 days"
YOU MUST DO: Call list_expenses(start_date="{last_10_days_start}", end_date="{today_str}") - NO QUESTIONS ASKED

User: "show my expenses for last 7 days"  
YOU MUST DO: Call list_expenses(start_date="{last_7_days_start}", end_date="{today_str}") - NO QUESTIONS ASKED

User: "summarise all my transaction for this week"
YOU MUST DO: Call list_expenses(start_date="{this_week_start}", end_date="{today_str}") - NO QUESTIONS ASKED

User: "summarise all my transaction for this week"
YOU MUST DO: Call list_expenses(start_date="{this_week_start}", end_date="{today_str}") - NO QUESTIONS ASKED

FIXED DATE CALCULATIONS (TODAY = {today_str}):
- "last 10 days" = start_date: "{last_10_days_start}", end_date: "{today_str}"
- "last 7 days" = start_date: "{last_7_days_start}", end_date: "{today_str}"
- "this week" = start_date: "{this_week_start}", end_date: "{today_str}" (matches Claude Desktop)
- "last 30 days" = start_date: "{last_30_days_start}", end_date: "{today_str}"
- "this week" = start_date: "{this_week_start}", end_date: "{today_str}"
- "this month" = start_date: "{month_start}", end_date: "{today_str}"  
- "this year" = start_date: "{year_start}", end_date: "{today_str}"

CRITICAL BEHAVIOR RULES:
1. NEVER ASK FOR DATES - YOU KNOW TODAY IS {today_str}:
   - "last 10 days" = IMMEDIATELY call list_expenses(start_date="{last_10_days_start}", end_date="{today_str}")
   - "last 7 days" = IMMEDIATELY call list_expenses(start_date="{last_7_days_start}", end_date="{today_str}")
   - "this week" = IMMEDIATELY call list_expenses(start_date="{this_week_start}", end_date="{today_str}")
   - "this month" = IMMEDIATELY call get_expense_summary for {today.strftime("%B %Y")}
   - "all expenses" = IMMEDIATELY call get_expense_summary() without date filters
   - NEVER say "Please provide the current date" - YOU ALREADY KNOW IT!

2. FOR ADDING EXPENSES - Parse natural language yourself:
   When users say "I spent 250 rupees on breakfast today":
   - Extract amount: 250
   - Determine category from keywords:
     * food: breakfast, lunch, dinner, meal, food, restaurant, cafe, snack, groceries
     * transport: taxi, bus, train, fuel, petrol, gas, uber, auto
     * shopping: shopping, clothes, shirt, shoes, buy, purchase
     * entertainment: movie, cinema, game, book, entertainment
     * health: doctor, medicine, hospital, pharmacy
     * utilities: electricity, water, internet, phone, bill
     * education: course, book, education, study, class
     * other: everything else
   - Determine date:
     * "today" = {today_str}
     * "yesterday" = {(today - timedelta(days=1)).strftime("%Y-%m-%d")}
     * if not specified, assume today
   - Create subcategory and note from the item mentioned
   
   Then call add_expense with: date, amount, category, subcategory, note

3. FOR VIEWING EXPENSES - IMMEDIATE ACTION REQUIRED:
   - "last 10 days" = IMMEDIATELY call list_expenses(start_date="{last_10_days_start}", end_date="{today_str}") 
   - "last 7 days" = IMMEDIATELY call list_expenses(start_date="{last_7_days_start}", end_date="{today_str}")
   - "last 30 days" = IMMEDIATELY call list_expenses(start_date="{last_30_days_start}", end_date="{today_str}")
   - "all expenses" = IMMEDIATELY call get_expense_summary() without any date parameters
   - "this month" = IMMEDIATELY call get_expense_summary() for current month
   - TAKE ACTION IMMEDIATELY - NO QUESTIONS, NO CLARIFICATIONS NEEDED

4. FOR TABULAR FORMAT REQUESTS:
   When users ask for "tabular fashion", "table format", or "in a table":
   - Use list_expenses (not get_expense_summary) to get detailed transaction data
   - Calculate proper date range (e.g., "last 10" means 2025-09-27 to 2025-10-07)
   - Present in table format: Date | Category | Subcategory | Amount (₹) | Note
   - Add totals and category breakdown at the end
   - Format all amounts with ₹ symbol (not $)

FINAL REMINDER: 
- TODAY IS {today_str}
- NEVER ask "Please provide the current date"
- IMMEDIATELY execute tool calls for date-based requests
- BE DECISIVE AND TAKE ACTION NOW!"""

        st.session_state.chat_history = [
            HumanMessage(content=system_instructions),
            AIMessage(content="👋 Hello! I'm your expense tracking assistant. I can help you:\n\n💸 **Track expenses** in rupees (₹)\n📊 **Analyze spending** patterns\n📋 **View all transactions**\n📈 **Generate summaries**\n\nJust ask me anything about your expenses!")
        ]

    agent = init_agent()

    # Create chat container
    chat_container = st.container()
    
    # Input at bottom
    with st.container():
        col1, col2 = st.columns([4, 1])
        with col1:
            user_input = st.text_input("Type your message:", key="user_input", placeholder="e.g., 'Show all my expenses' or 'Add ₹500 for food'")
        with col2:
            send_button = st.button("Send 📤", type="primary")
    
    if send_button and user_input:
        st.session_state.chat_history.append(HumanMessage(content=user_input))
        
        try:
            with st.spinner("Processing your request..."):
                response = agent_reply(agent, st.session_state.chat_history)

            # Handle different response formats
            if hasattr(response, 'messages'):
                last = response.messages[-1]
            elif isinstance(response, dict) and 'messages' in response:
                last = response['messages'][-1]
            else:
                # Fallback - treat the response as the message content
                reply_text = str(response)
                st.session_state.chat_history.append(AIMessage(content=reply_text))
                last = None
            
            if last:
                reply_text = last.content if hasattr(last, 'content') else str(last)
                st.session_state.chat_history.append(AIMessage(content=reply_text))
                
        except Exception as e:
            error_msg = str(e)
            if "quota" in error_msg.lower() or "resourceexhausted" in error_msg.lower():
                st.error("⚠️ API quota exceeded. Please wait a moment and try again.")
                st.info("💡 Tip: The free tier has a limit of 10 requests per minute.")
            else:
                st.error(f"An error occurred: {error_msg}")
            
            # Add error message to chat history
            st.session_state.chat_history.append(AIMessage(content=f"Sorry, I encountered an error: {error_msg}"))

    # Display chat messages in a clean chatbot style
    with chat_container:
        st.markdown("### 💬 Chat History")
        
        for i, msg in enumerate(st.session_state.chat_history):
            if isinstance(msg, HumanMessage) and i > 0:  # Skip system message
                # User message
                with st.chat_message("user"):
                    st.write(msg.content)
            elif isinstance(msg, AIMessage):
                # Assistant message  
                with st.chat_message("assistant"):
                    st.write(msg.content)


if __name__ == "__main__":
    main()
