import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import google.generativeai as genai
from dotenv import load_dotenv
from fastmcp import FastMCP

# Load environment variables
load_dotenv()

# Configuration
SERVER_NAME = "expense-tracker"
SERVER_VERSION = "1.0.0"
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(PROJECT_DIR, "data", "expenses.db")
CATEGORIES_PATH = os.path.join(PROJECT_DIR, "data", "categories.json")

# Ensure data directory exists
os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)

# Initialize FastMCP
mcp = FastMCP(SERVER_NAME)

def init_database():
    """Initialize the SQLite database with proper schema"""
    try:
        with sqlite3.connect(DB_PATH) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS expenses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    date TEXT NOT NULL,
                    amount REAL NOT NULL,
                    category TEXT NOT NULL,
                    subcategory TEXT DEFAULT '',
                    note TEXT DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_date ON expenses(date)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_expenses_category ON expenses(category)")
            
            # Create default categories if they don't exist
            if not os.path.exists(CATEGORIES_PATH):
                default_categories = {
                    "categories": [
                        {"name": "food", "subcategories": ["groceries", "dining", "snacks"]},
                        {"name": "transport", "subcategories": ["fuel", "public_transport", "taxi"]},
                        {"name": "utilities", "subcategories": ["electricity", "water", "internet"]},
                        {"name": "entertainment", "subcategories": ["movies", "games", "books"]},
                        {"name": "shopping", "subcategories": ["clothing", "electronics", "household"]},
                        {"name": "health", "subcategories": ["medical", "pharmacy", "fitness"]},
                        {"name": "education", "subcategories": ["courses", "books", "materials"]},
                        {"name": "other", "subcategories": ["miscellaneous"]}
                    ]
                }
                with open(CATEGORIES_PATH, 'w') as f:
                    json.dump(default_categories, f, indent=2)
    except Exception as e:
        print(f"Database initialization failed: {e}", file=sys.stderr)
        raise

def setup_gemini() -> Optional[object]:
    """Setup Gemini AI for intelligent expense processing"""
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key or api_key == "your_gemini_api_key_here":
        return None
    
    try:
        genai.configure(api_key=api_key)
        model = genai.GenerativeModel('gemini-2.5-flash')
        return model
    except Exception as e:
        print(f"Gemini setup failed: {e}", file=sys.stderr)
        return None

# Initialize components
init_database()
gemini_model = setup_gemini()

# MCP Tools
@mcp.tool()
async def add_expense(
    date: str,
    amount: float,
    category: str,
    subcategory: str = "",
    note: str = ""
) -> Dict:
    """Add a new expense entry to the database"""
    try:
        # Validate date format
        datetime.strptime(date, "%Y-%m-%d")
        
        if amount <= 0:
            return {"status": "error", "message": "Amount must be positive"}
        
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.execute(
                "INSERT INTO expenses (date, amount, category, subcategory, note) VALUES (?, ?, ?, ?, ?)",
                (date, amount, category, subcategory, note)
            )
            expense_id = cursor.lastrowid
            conn.commit()
            
        return {
            "status": "success",
            "id": expense_id,
            "message": f"Added expense: ₹{amount} for {category}"
        }
    except ValueError as e:
        return {"status": "error", "message": f"Invalid date format. Use YYYY-MM-DD: {e}"}
    except Exception as e:
        return {"status": "error", "message": f"Database error: {e}"}

@mcp.tool()
async def list_expenses(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    category: Optional[str] = None,
    limit: int = 50
) -> List[Dict]:
    """List expenses with optional filtering"""
    try:
        with sqlite3.connect(DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            
            query = "SELECT * FROM expenses WHERE 1=1"
            params = []
            
            if start_date:
                query += " AND date >= ?"
                params.append(start_date)
            
            if end_date:
                query += " AND date <= ?"
                params.append(end_date)
            
            if category:
                query += " AND category = ?"
                params.append(category)
            
            query += " ORDER BY date DESC, created_at DESC LIMIT ?"
            params.append(limit)
            
            cursor.execute(query, params)
            expenses = [dict(row) for row in cursor.fetchall()]
            
        return expenses
    except Exception as e:
        return [{"error": f"Failed to list expenses: {e}"}]

@mcp.tool()
async def get_expense_summary(
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    category: Optional[str] = None
) -> Dict:
    """Get expense summary with totals and category breakdown"""
    try:
        with sqlite3.connect(DB_PATH) as conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            
            # Build base query
            where_clause = "WHERE 1=1"
            params = []
            
            if start_date:
                where_clause += " AND date >= ?"
                params.append(start_date)
            
            if end_date:
                where_clause += " AND date <= ?"
                params.append(end_date)
            
            if category:
                where_clause += " AND category = ?"
                params.append(category)
            
            # Get total amount
            cursor.execute(f"SELECT SUM(amount) as total FROM expenses {where_clause}", params)
            total_result = cursor.fetchone()
            total_amount = total_result["total"] if total_result["total"] else 0
            
            # Get category breakdown
            cursor.execute(f"""
                SELECT category, COUNT(*) as count, SUM(amount) as total, AVG(amount) as avg
                FROM expenses {where_clause}
                GROUP BY category
                ORDER BY total DESC
            """, params)
            categories = [dict(row) for row in cursor.fetchall()]
            
            # Get transaction count
            cursor.execute(f"SELECT COUNT(*) as count FROM expenses {where_clause}", params)
            count_result = cursor.fetchone()
            transaction_count = count_result["count"] if count_result else 0
            
        return {
            "total_amount": total_amount,
            "transaction_count": transaction_count,
            "categories": categories,
            "period": {
                "start_date": start_date,
                "end_date": end_date,
                "category_filter": category
            }
        }
    except Exception as e:
        return {"error": f"Failed to generate summary: {e}"}

@mcp.tool()
async def delete_expense(expense_id: int) -> Dict:
    """Delete an expense by ID"""
    try:
        with sqlite3.connect(DB_PATH) as conn:
            cursor = conn.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
            if cursor.rowcount == 0:
                return {"status": "error", "message": f"Expense with ID {expense_id} not found"}
            conn.commit()
            
        return {"status": "success", "message": f"Deleted expense ID {expense_id}"}
    except Exception as e:
        return {"status": "error", "message": f"Failed to delete expense: {e}"}

@mcp.tool()
async def analyze_expenses_with_ai(
    query: str,
    days: int = 30
) -> Dict:
    """Analyze expenses using AI with natural language queries"""
    if not gemini_model:
        return {
            "status": "error",
            "message": "AI analysis unavailable. Gemini API key not configured."
        }
    
    try:
        # Get recent expenses for context
        end_date = datetime.now().strftime("%Y-%m-%d")
        start_date = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        
        expenses = await list_expenses(start_date, end_date)
        summary = await get_expense_summary(start_date, end_date)
        
        # Load categories
        with open(CATEGORIES_PATH, 'r') as f:
            categories = json.load(f)
        
        # Create AI prompt
        prompt = f"""
You are an expense analysis assistant. Analyze the user's expenses and provide insights.

Available categories: {json.dumps(categories, indent=2)}

Recent expenses ({start_date} to {end_date}):
{json.dumps(expenses[:20], indent=2)}

Summary:
{json.dumps(summary, indent=2)}

User query: "{query}"

Provide a helpful analysis with insights, patterns, and recommendations.
Current date: {end_date}
"""
        
        response = gemini_model.generate_content(prompt)
        
        return {
            "status": "success",
            "query": query,
            "analysis": response.text.strip(),
            "data_period": f"{start_date} to {end_date}",
            "expenses_analyzed": len(expenses)
        }
    except Exception as e:
        return {
            "status": "error",
            "message": f"AI analysis failed: {e}"
        }

# MCP Resources
@mcp.resource("expense://categories", mime_type="application/json")
async def categories_resource() -> str:
    """Get available expense categories and subcategories"""
    try:
        with open(CATEGORIES_PATH, 'r') as f:
            return f.read()
    except Exception as e:
        return json.dumps({"error": f"Could not load categories: {e}"})

@mcp.resource("expense://recent", mime_type="application/json")
async def recent_expenses_resource() -> str:
    """Get recent expenses (last 30 days)"""
    try:
        end_date = datetime.now().strftime("%Y-%m-%d")
        start_date = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
        expenses = await list_expenses(start_date, end_date)
        return json.dumps(expenses, indent=2)
    except Exception as e:
        return json.dumps({"error": f"Could not load recent expenses: {e}"})

@mcp.resource("expense://summary", mime_type="application/json")
async def summary_resource() -> str:
    """Get expense summary for current month"""
    try:
        today = datetime.now()
        start_date = today.replace(day=1).strftime("%Y-%m-%d")
        end_date = today.strftime("%Y-%m-%d")
        summary = await get_expense_summary(start_date, end_date)
        return json.dumps(summary, indent=2)
    except Exception as e:
        return json.dumps({"error": f"Could not generate summary: {e}"})

# Run the server
if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=8000)